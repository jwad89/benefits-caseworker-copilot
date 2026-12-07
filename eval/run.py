"""One command for the whole evaluation:

    python -m eval.run            # all suites, exit 1 if any threshold misses
    python -m eval.run --suite qa # just the policy Q&A suite

Writes reports/eval_latest.json (every item, every metric) and reports/dashboard.html.
Thresholds come from eval/thresholds.json and were fixed before the systems existed.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bcc.citations import parse_citation  # noqa: E402
from bcc.evaluation import _norm, check_thresholds, grade_item, summarize  # noqa: E402
from bcc.kb.build import load_kb  # noqa: E402
from bcc.qa import PolicyQA  # noqa: E402


def load_questions(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def validate_gold(items: list[dict], kb) -> dict:
    """Check the test set itself: every expected citation must exist in the KB at
    that level or below, and its evidence quote must appear in that text."""
    problems = []
    for it in items:
        if not it.get("in_scope", True):
            continue
        texts = []
        for cid in it["expected"]:
            prefix = cid
            found = [c["text"] for c in kb.chunks
                     if c["id"] == prefix or c["id"].startswith(prefix + "(") or c["id"].startswith(prefix + ".")]
            if not found:  # expected may be deeper than our chunking: use the containing chunk
                cit = parse_citation(cid)
                path = cit.path
                while path and not found:
                    path = path[:-1]
                    anc = str(type(cit)(cit.source, cit.section, path))
                    found = [c["text"] for c in kb.chunks if c["id"] == anc]
            if not found:
                problems.append({"id": it["id"], "problem": f"expected citation not in KB: {cid}"})
            texts.extend(found)
        ev = _norm(it.get("evidence", ""))
        if ev and texts and not any(ev in _norm(t) for t in texts):
            problems.append({"id": it["id"], "problem": "evidence quote not found in expected citation text"})
    return {"checked": sum(1 for i in items if i.get("in_scope", True)), "problems": problems}


def run_qa(kb, items: list[dict], dense=None) -> dict:
    qa = PolicyQA(kb, dense=dense)
    qa.answer("warm up")  # first call pays one-off costs; not a test item
    rows = []
    for it in items:
        start = time.perf_counter()
        ans = qa.answer(it["question"], lang=it["lang"])
        ms = (time.perf_counter() - start) * 1000
        row = grade_item(it, ans, kb.lookup, ms)
        row["reason"] = ans.meta.get("reason")
        row["retrieval"] = ans.meta.get("retrieval")
        rows.append(row)
    summary = summarize(rows)
    summary["retrieval"] = ("dense " + dense.model + f"@{dense.dimensions}") if dense else "bm25"
    summary["bm25_fallbacks"] = dense.misses if dense else None
    return {"summary": summary, "items": rows}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", choices=["all", "qa", "documents", "isolation", "agent"], default="all")
    ap.add_argument("--questions", default=str(ROOT / "eval/questions.jsonl"))
    ap.add_argument("--split", choices=["all", "tune", "holdout"], default="all",
                    help="eval/split.json: tune is for diagnosis, holdout is reported untouched")
    ap.add_argument("--cases", default=None, help="case folder for the documents suite (default data/cases)")
    ap.add_argument("--seed", type=int, default=None, help="generate --cases with this seed if it is empty")
    ap.add_argument("--retrieval", choices=["auto", "dense", "bm25"], default="auto",
                    help="auto: dense if data/embeddings has the vectors (or a key is set), else bm25")
    ap.add_argument("--out", default=str(ROOT / "reports/eval_latest.json"))
    args = ap.parse_args(argv)

    thresholds = json.loads((ROOT / "eval/thresholds.json").read_text(encoding="utf-8"))
    report = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "data": "synthetic test items and public rules only", "suites": {}}
    failed = []

    if args.suite in ("all", "qa"):
        kb = load_kb(ROOT)
        items = load_questions(Path(args.questions))
        if args.split != "all":
            split = json.loads((ROOT / "eval/split.json").read_text(encoding="utf-8"))["split"]
            items = [i for i in items if split[i["id"].removesuffix("-es")] == args.split]
        report["split"] = args.split
        report["kb"] = {"chunks": len(kb.chunks), "manifest": kb.manifest}
        report["gold_check"] = validate_gold(items, kb)
        dense = None
        if args.retrieval != "bm25":
            from bcc.dense import load_dense
            dense = load_dense(kb)
            if dense is None and args.retrieval == "dense":
                raise SystemExit("--retrieval dense: no cached chunk vectors in data/embeddings")
        qa = run_qa(kb, items, dense)
        qa["thresholds"] = [dict(zip(("metric", "value", "threshold", "passed"), r))
                            for r in check_thresholds(qa["summary"], thresholds["qa"])]
        report["suites"]["qa"] = qa

    if args.suite in ("all", "documents"):
        try:
            from eval.suites import run_documents
            cases = Path(args.cases) if args.cases else None
            if cases and args.seed is not None and not (cases.exists() and any(cases.iterdir())):
                from bcc.docs.synth import make_corpus
                make_corpus(cases, seed=args.seed)
            report["suites"]["documents"] = run_documents(ROOT, thresholds["documents"], cases)
        except ImportError:
            report["suites"]["documents"] = {"status": "not built yet"}

    if args.suite in ("all", "isolation", "agent"):
        try:
            from eval.suites import run_controls
            report["suites"].update(run_controls(ROOT, thresholds, which=args.suite))
        except ImportError:
            report["suites"]["controls"] = {"status": "not built yet"}

    for name, suite in report["suites"].items():
        for t in suite.get("thresholds", []):
            if not t["passed"]:
                failed.append(f"{name}.{t['metric']}={t['value']} (needs {t['threshold']})")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    from bcc.dashboard import write_dashboard
    try:
        source = out.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        source = out.name
    write_dashboard(report, out.parent / "dashboard.html", source)

    for name, suite in report["suites"].items():
        print(f"== {name}")
        for t in suite.get("thresholds", []):
            v = t["value"]
            v = f"{v:.3f}" if isinstance(v, float) else v
            print(f"   {'PASS' if t['passed'] else 'MISS'}  {t['metric']:<28} {v}  (threshold {t['threshold']})")
        if "status" in suite:
            print("   ", suite["status"])
    if "gold_check" in report:
        g = report["gold_check"]
        print(f"== gold labels: {g['checked']} in-scope items checked, {len(g['problems'])} problems")
    print(f"report: {out}")
    print("RESULT:", "ALL THRESHOLDS PASS" if not failed else f"{len(failed)} MISSED: " + "; ".join(failed))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
