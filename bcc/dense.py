"""Multilingual dense retrieval over the knowledge base, fused with BM25.

Why: BM25 only matches words. People ask "can my roommate and I apply
separately"; the rule says "customarily purchase food and prepare meals
together". A multilingual embedding model puts both near each other, and it
reads Spanish directly, with no glossary in between.

How:
- Chunk vectors come from an embedding model on OpenRouter and are cached in
  data/embeddings/ (committed), so search runs offline once built.
- A live question's vector is kept in memory only. The cache folder is committed,
  so writing a caller's question there would be one commit away from publishing
  it. The evaluation, whose questions are public test items, opts in with
  `persist_queries=True`.
- A question's vector comes from the same cache, or from the API when a key is
  set. With neither, `query_vector` returns None and the caller falls back to
  BM25 alone. A missing key never breaks the product.
- Rankings are combined with reciprocal rank fusion (RRF): each list votes
  1 / (k + rank). RRF needs no score calibration between the two systems.
"""
from __future__ import annotations

import math
from pathlib import Path

from .openrouter import OpenRouterClient, OpenRouterError

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data/embeddings"
MAX_CHARS = 6000


def chunk_text(chunk: dict) -> str:
    heads = " > ".join(chunk.get("subheadings", []))
    return f"{chunk['title']}\n{heads}\n{chunk['text']}"[:MAX_CHARS]


def _norm(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def rrf(rankings: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    score: dict[int, float] = {}
    for ranking in rankings:
        for rank, doc in enumerate(ranking):
            score[doc] = score.get(doc, 0.0) + 1.0 / (k + rank + 1)
    return sorted(score.items(), key=lambda x: (-x[1], x[0]))


class DenseIndex:
    def __init__(self, chunks: list[dict], model: str, dimensions: int | None = None,
                 client: OpenRouterClient | None = None, build: bool = False, persist_queries: bool = False):
        self.model, self.dimensions = model, dimensions
        self.persist_queries = persist_queries
        self.client = client or OpenRouterClient(cache_dir=CACHE)
        texts = [chunk_text(c) for c in chunks]
        vecs = self.client.cached_only(model, texts, dimensions)
        if vecs is None:
            if not build:
                raise FileNotFoundError(f"no cached chunk vectors for {model}; build with eval/embedding_bakeoff.py")
            vecs = self.client.embed(model, texts, dimensions=dimensions)
        self.vectors = [_norm(v) for v in vecs]
        self.misses = 0  # questions with no cached vector and no key

    def query_vector(self, text: str) -> list[float] | None:
        cached = self.client.cached_only(self.model, [text], self.dimensions)
        if cached:
            return _norm(cached[0])
        if not self.client.available:
            self.misses += 1
            return None
        try:
            return _norm(self.client.embed(self.model, [text], dimensions=self.dimensions,
                                           persist=self.persist_queries)[0])
        except OpenRouterError:
            self.misses += 1
            return None

    def search(self, qvec: list[float], k: int = 50, allowed=None) -> list[tuple[int, float]]:
        ids = range(len(self.vectors)) if allowed is None else allowed
        scored = [(i, sum(a * b for a, b in zip(qvec, self.vectors[i]))) for i in ids]
        scored.sort(key=lambda x: (-x[1], x[0]))
        return scored[:k]


# Picked on the tune split only (eval/embedding_bakeoff.py, reports/embedding_bakeoff_tune.json).
DEFAULT_MODEL = "google/gemini-embedding-2"
DEFAULT_DIMENSIONS = 1024


def load_dense(kb, client: OpenRouterClient | None = None) -> DenseIndex | None:
    """The default dense index from the committed cache, or None if it has not been built."""
    try:
        return DenseIndex(kb.chunks, DEFAULT_MODEL, DEFAULT_DIMENSIONS, client=client)
    except FileNotFoundError:
        return None
