"""Eval suites beyond policy Q&A: documents, isolation and the applicant agent."""
from __future__ import annotations

import json
from pathlib import Path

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
    from bcc.docs.synth import make_corpus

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
