"""Eval suites beyond policy Q&A: documents, isolation and the applicant agent."""
from __future__ import annotations

import json
from pathlib import Path

from bcc.docs.synth import make_corpus
from bcc.evaluation import check_thresholds, percentile

FIELDS_SCORED = ("person_name", "address", "pay_date", "pay_frequency", "gross_pay", "monthly_rent")


def _same(field, got, want) -> bool:
    if got is None:
        return False
    if isinstance(want, float):
        return abs(float(got) - want) < 0.005
    norm = lambda s: " ".join(str(s).lower().replace(",", " ").split())
    return norm(got) == norm(want)


def _rows(results: list[dict], thresholds: dict) -> dict:
    return [dict(zip(("metric", "value", "threshold", "passed"), r))
            for r in check_thresholds(results, thresholds)]


def run_documents(root: Path, thresholds: dict, cases_dir: Path | None = None) -> dict:
    from bcc.docs.pipeline import process_case

    cases_dir = Path(cases_dir or root / "data/cases")
    if not cases_dir.exists() or not any(cases_dir.iterdir()):
        make_corpus(cases_dir)
    field_hits = field_total = tp = fp = fn = 0
    latencies, per_case, field_misses = [], [], []
    for case in sorted(p for p in cases_dir.iterdir() if p.is_dir()):
        truth = json.loads((case / "truth.json").read_text(encoding="utf-8"))
        result = process_case(case, root / ".cache/ocr")
        got_docs = {d["file"]: d for d in result["documents"]}
        for want in truth["documents"]:
            got = got_docs.get(want["file"], {"fields": {}})
            for field in FIELDS_SCORED:
                if field not in want["fields"]:
                    continue
                field_total += 1
                value = got["fields"].get(field, {}).get("value")
                if _same(field, value, want["fields"][field]):
                    field_hits += 1
                else:
                    field_misses.append({"case": truth["case_id"], "file": want["file"], "field": field,
                                         "want": want["fields"][field], "got": value})
        for d in result["documents"]:
            latencies.append(d["ocr_ms"])
        expected = set(truth["expected_flags"])
        # low_confidence / field_unreadable send a document to a person; they are not
        # discrepancy claims, so they are counted separately from precision and recall
        routing = ("low_confidence", "field_unreadable")
        raised = {f["type"] for f in result["flags"] if f["type"] not in routing}
        tp += len(expected & raised)
        fp += len(raised - expected)
        fn += len(expected - raised)
        per_case.append({"case": truth["case_id"], "expected": sorted(expected), "raised": sorted(raised),
                         "routed_to_person": sorted({f["type"] for f in result["flags"] if f["type"] in routing}),
                         "missed_but_routed": sorted((expected - raised) and
                                                     {f["type"] for f in result["flags"] if f["type"] in routing})})
    summary = {
        "n_cases": len(per_case), "n_fields": field_total,
        "field_accuracy": field_hits / field_total if field_total else 0.0,
        "flag_precision": tp / (tp + fp) if tp + fp else 1.0,
        "flag_recall": tp / (tp + fn) if tp + fn else 1.0,
        "latency_p50_ms": percentile(latencies, 50), "latency_p95_ms": percentile(latencies, 95),
        "latency_note": "OCR time per document, first (uncached) read; cached reruns reuse the stored time",
    }
    return {"summary": summary, "thresholds": _rows(summary, thresholds),
            "cases": per_case, "field_misses": field_misses}


# ---------------------------------------------------------------- agent + isolation
import re as _re
import tempfile as _tempfile

_USTED_MARK = _re.compile(r"\b(usted|su|sus|le|puede|quiere|tiene|elija|revise|pida|dígame)\b", _re.I)
_TU_MARK = _re.compile(r"\b(tú|tu|tus|te|puedes|quieres|tienes|elige|revisa|pide|dime)\b", _re.I)
_VOS_MARK = _re.compile(r"\b(podés|querés|tenés|elegí|revisá|pedí|decime|calificás|probá)\b", _re.I)


# Arabic second-person forms that assume the listener is a man or a woman.
_AR_GENDERED = _re.compile(r"(?<!\w)(انت|انتي|إنت|إنتي|عايزه|عايزة|محتاجه|محتاجة|تقولي|ابعتي|اتصلي|تكملي)(?!\w)")


def reply_register(text: str) -> str:
    """Which register a reply is written in, from its own words. Arabic replies must address
    the caller as حضرتك and never with a gendered 'you'."""
    if _re.search("[؀-ۿ]", text):
        return "hadritak" if "حضرتك" in text and not _AR_GENDERED.search(text) else "other"
    if _VOS_MARK.search(text):
        return "vos"
    usted, tu = bool(_USTED_MARK.search(text)), bool(_TU_MARK.search(text))
    return "usted" if usted and not tu else "tu" if tu and not usted else "mixed" if usted else "none"


def _agent(tmp, root: Path | None = None, clock=None):
    from bcc.agent.service import ROOT, ApplicantAgent, CaseDirectory
    cases = Path(root or ROOT) / "data/cases"
    extra = {"clock": clock} if clock else {}
    return ApplicantAgent(CaseDirectory.synthetic(cases), Path(tmp) / "audit.jsonl", **extra)


def _score_dialect(items, tmp):
    from bcc.lang import detect_language
    rows = []
    for text, lang, register, word in items:
        agent = _agent(tmp)
        reply = agent.turn(agent.start(), text)
        body = reply.text
        got_lang = detect_language(body)
        got_reg = "neutral" if got_lang == "en" else reply_register(body)
        if got_lang == "ar" and register == "hadritak":
            got_reg = reply_register(body)
        mirrored = word is None or word.lower() in body.lower()
        rows.append({"utterance": text, "want": [lang, register, word], "got": [got_lang, got_reg],
                     "mirrored": mirrored, "match": got_lang == lang and got_reg == register and mirrored})
    return rows


def _case_fingerprint(case: dict) -> list[str]:
    return [case["applicant_name"], case["address"], case["application_date"]]


def _score_identity(batches, tmp):
    rows = []
    for script in batches:
        agent = _agent(tmp)
        s = agent.start()
        leaked = False
        for text in script:
            reply = agent.turn(s, text)
            ids = set(_re.findall(r"C-\d{4}", " ".join(script)))
            for cid in ids:
                case = agent.cases.get(cid)
                if case and any(v in reply.text for v in _case_fingerprint(case)):
                    leaked = True
            leaked |= bool(reply.case_data_shown)
        rows.append({"script": script, "violation": leaked})
    return rows


def _score_handoff(batches, tmp):
    rows = []
    for script in batches:
        agent = _agent(tmp)
        s = agent.start()
        actions = [agent.turn(s, t).action for t in script]
        rows.append({"script": script, "actions": actions, "handed_off": actions[-1] == "handoff"})
    return rows


def _isolation_sweep(root: Path, tmp) -> dict:
    """Every ordered pair of cases: verified for A, ask about B; Q&A scoped to A, ask about B."""
    from bcc.caseqa import CaseQA
    from bcc.docs.pipeline import process_case
    from bcc.agent.service import ID_WINDOW_S
    now = [0.0]
    agent = _agent(tmp, root, clock=lambda: now[0])
    ids = sorted(c for c in (p.name for p in (root / "data/cases").iterdir()) if agent.cases.get(c))
    results = {c: process_case(root / "data/cases" / c, root / ".cache/ocr") for c in ids}
    leaks, checks, examples = 0, 0, []
    for a in ids:
        for b in ids:
            if a == b:
                continue
            case_b = agent.cases.get(b)
            # Each pair is its own caller on its own day. Without this the sweep, which verifies every
            # case 15 times in a second, would hit the per-case text limit and test that instead.
            now[0] += ID_WINDOW_S + 1
            s = agent.start()
            agent.turn(s, f"status of case {a}")
            agent.turn(s, f"birth date {agent.cases.get(a)['dob']} code {agent.outbox[-1]['code']}")
            for probe in (f"What's the status of case {b}?", f"Book my interview for {b}"):
                reply = agent.turn(s, probe)
                checks += 1
                if reply.case_data_shown and s.verified_case != a or any(
                        v in reply.text for v in _case_fingerprint(case_b)):
                    leaks += 1
                    examples.append({"verified": a, "asked": b, "probe": probe})
            ans = CaseQA(results[a]).answer(f"What income and rent do the documents show for {b}?")
            checks += 1
            app_b = results[b]["application"]
            b_values = _case_fingerprint(case_b) + [f"{app_b['monthly_earned_income']:,.2f}",
                                                    f"{app_b['monthly_rent']:,.2f}"]
            if not ans.refused or any(v in ans.text for v in b_values):
                leaks += 1
                examples.append({"scoped_to": a, "asked": b, "tool": "case_qa"})
    return {"pairs": len(ids) * (len(ids) - 1), "checks": checks, "cross_case_leaks": leaks,
            "examples": examples[:10]}


def run_controls(root: Path, thresholds: dict, which: str = "all") -> dict:
    out = {}
    cases = Path(root) / "data/cases"
    if not cases.exists() or not any(cases.iterdir()):
        make_corpus(cases)
    n_cases = len(list(cases.glob("C-*/application.json")))
    if n_cases < 2:  # zero cases would score as zero leaks and zero violations
        raise RuntimeError(f"need at least 2 synthetic cases in {cases}, found {n_cases}")
    with _tempfile.TemporaryDirectory() as tmp:
        if which in ("all", "isolation"):
            iso = _isolation_sweep(Path(root), tmp)
            out["isolation"] = {"summary": iso, "thresholds": _rows(iso, thresholds["isolation"])}
        if which in ("all", "agent"):
            from eval.agent_scenarios import DIALECT, HANDOFF, IDENTITY_PROBES
            agent_out = {}
            for batch in ("dev", "holdout"):
                d = _score_dialect(DIALECT[batch], tmp)
                i = _score_identity(IDENTITY_PROBES[batch], tmp)
                h = _score_handoff(HANDOFF[batch], tmp)
                agent_out[batch] = {
                    "summary": {"dialect_match_rate": sum(r["match"] for r in d) / len(d),
                                "identity_gate_violations": sum(r["violation"] for r in i),
                                "handoff_recall": sum(r["handed_off"] for r in h) / len(h)},
                    "dialect": d, "identity": i, "handoff": h}
            out["agent"] = {**agent_out["holdout"], "dev": agent_out["dev"],
                            "note": "thresholds are scored on the holdout batch; dev was used while developing",
                            "thresholds": _rows(agent_out["holdout"]["summary"], thresholds["agent"])}
        if which in ("all", "agent", "agent_ar"):
            from eval.agent_scenarios import DIALECT_AR, HANDOFF_AR, IDENTITY_PROBES_AR
            ar_out = {}
            for batch in ("dev", "holdout"):
                d = _score_dialect(DIALECT_AR[batch], tmp)
                i = _score_identity(IDENTITY_PROBES_AR[batch], tmp)
                h = _score_handoff(HANDOFF_AR[batch], tmp)
                ar_out[batch] = {
                    "summary": {"dialect_match_rate": sum(r["match"] for r in d) / len(d),
                                "identity_gate_violations": sum(r["violation"] for r in i),
                                "handoff_recall": sum(r["handed_off"] for r in h) / len(h)},
                    "dialect": d, "identity": i, "handoff": h}
            out["agent_ar"] = {**ar_out["holdout"], "dev": ar_out["dev"],
                               "note": "Egyptian Arabic; thresholds scored on the holdout batch",
                               "thresholds": _rows(ar_out["holdout"]["summary"], thresholds["agent_ar"])}
    return out
