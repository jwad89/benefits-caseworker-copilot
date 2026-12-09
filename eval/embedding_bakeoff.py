"""Pick the embedding model on the TUNE split only, by raw retrieval hit@3.

Usage (needs OPENROUTER_API_KEY the first time; reruns use the cache):
    python -m eval.embedding_bakeoff
    python -m eval.embedding_bakeoff --models qwen/qwen3-embedding-8b@1024

For each model: BM25 alone, dense alone, and BM25+dense fused with RRF.
The held-out split is never read here.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from bcc.citations import any_match, parse_citation
from bcc.dense import CACHE, DenseIndex, rrf
from bcc.kb.build import load_kb
from bcc.kb.index import tokenize
from bcc.openrouter import OpenRouterClient
from bcc.qa import PolicyQA

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = ["qwen/qwen3-embedding-8b@1024", "baai/bge-m3", "cohere/embed-multilingual-v3.0",
              "google/gemini-embedding-2@1024", "openai/text-embedding-3-large@1024",
              "intfloat/multilingual-e5-large"]


def tune_items() -> list[dict]:
    split = json.loads((ROOT / "eval/split.json").read_text(encoding="utf-8"))["split"]
    items = [json.loads(l) for l in (ROOT / "eval/questions.jsonl").read_text(encoding="utf-8").splitlines() if l]
    return [i for i in items if split[i["pair"]] == "tune" and i.get("in_scope", True) and i.get("expected")]


def hit3(kb, ranked: list[int], expected) -> bool:
    return any_match([parse_citation(kb.chunks[i]["id"]) for i in ranked[:3]], expected)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="*", default=CANDIDATES)
    ap.add_argument("--rrf-k", type=int, default=60)
    args = ap.parse_args(argv)
    kb = load_kb(ROOT)
    qa = PolicyQA(kb)
    items = tune_items()
    client = OpenRouterClient(cache_dir=CACHE)
    bm25 = {}
    for it in items:
        hits, _ = qa.retrieve(it["question"], it["lang"], {"cfr", "va"})
        bm25[it["id"]] = [i for i, _ in hits] + [i for i, _ in kb.index.search(
            tokenize(it["question"]), k=50) if i not in {h for h, _ in hits}]
    results = {}
    for spec in args.models:
        model, _, dims = spec.partition("@")
        try:
            dense = DenseIndex(kb.chunks, model, int(dims) if dims else None, client=client, build=True,
                               persist_queries=True)   # public test questions: cached so reruns are offline
            qv = {it["id"]: dense.query_vector(it["question"]) for it in items}
        except Exception as e:  # report and move on; one bad model must not stop the bake-off
            results[spec] = {"error": str(e)[:200]}
            print(spec, "ERROR", str(e)[:200], flush=True)
            continue
        row = {}
        for lang in ("en", "es"):
            sub = [it for it in items if it["lang"] == lang]
            counts = {"bm25": 0, "dense": 0, "rrf": 0}
            for it in sub:
                exp = [parse_citation(c) for c in it["expected"]]
                d = [i for i, _ in dense.search(qv[it["id"]], k=50)]
                fused = [i for i, _ in rrf([bm25[it["id"]][:50], d], k=args.rrf_k)]
                counts["bm25"] += hit3(kb, bm25[it["id"]], exp)
                counts["dense"] += hit3(kb, d, exp)
                counts["rrf"] += hit3(kb, fused, exp)
            row[lang] = {k: round(v / len(sub), 3) for k, v in counts.items()} | {"n": len(sub)}
        results[spec] = row
        print(spec, json.dumps(row), f"spent so far ${client.spent:.4f}", flush=True)
    out = ROOT / "reports/embedding_bakeoff_tune.json"
    out.write_text(json.dumps({"split": "tune", "rrf_k": args.rrf_k, "results": results,
                               "spent_usd": round(client.spent, 4)}, indent=1), encoding="utf-8")
    print("wrote", out, f"total spent ${client.spent:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
