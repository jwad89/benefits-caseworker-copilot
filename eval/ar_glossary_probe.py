"""Tune-only probe, kept as the record of a rejected option.

Question: does appending the Arabic glossary's English terms to an Arabic question
improve dense ranking? It did on tune items, but the glossary was written by the
author of the Arabic questions, so the gain could be fitted to them. The option
was rejected; retrieval embeds the Arabic question alone. Held-out items are not used.

Usage: python -m eval.ar_glossary_probe   (reads cached vectors; embeds any missing ones)
Writes reports/ar_glossary_probe_tune.json.
"""
from __future__ import annotations

import json
from pathlib import Path

from bcc.citations import any_match, parse_citation
from bcc.dense import load_dense
from bcc.kb.build import load_kb
from bcc.lang import translate_query_ar

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    kb = load_kb(ROOT)
    dense = load_dense(kb)
    split = json.loads((ROOT / "eval/split.json").read_text(encoding="utf-8"))["split"]
    items = [json.loads(line) for line in (ROOT / "eval/questions.jsonl").read_text(encoding="utf-8").splitlines() if line]
    items = [i for i in items if i["lang"] == "ar" and i["in_scope"] and split[i["pair"]] == "tune"]
    variants = {"question_only": lambda q: q, "question_plus_glossary_terms": lambda q: q + "\n(" + translate_query_ar(q) + ")"}
    out = {}
    for name, make in variants.items():
        hits = 0
        for it in items:
            top = [parse_citation(kb.chunks[i]["id"]) for i, _ in dense.search(dense.query_vector(make(it["question"])), k=3)]
            hits += any_match(top, [parse_citation(c) for c in it["expected"]])
        out[name] = {"hits_at_3": hits, "n": len(items), "rate": round(hits / len(items), 3)}
    report = {"split": "tune", "lang": "ar", "results": out,
              "decision": "rejected: the glossary and the questions share an author, so the gain may be fitted"}
    (ROOT / "reports/ar_glossary_probe_tune.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
