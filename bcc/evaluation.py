"""Evaluation metrics for cited policy answers.

Every system under test returns an Answer: the reply text, the claims it makes
(each claim paired with ONE citation), the ranked citations it shows, and whether
it abstained. Grading never trusts the system's own view of its citations:

  * citation hit@k  - does any of the top-k shown citations match an expected one
  * grounding       - is each claim's text actually present in the cited source
  * abstention      - out-of-scope questions must be declined; in-scope must not be
  * latency         - wall clock per answer
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Callable

from .citations import Citation, any_match, parse_citation

Lookup = Callable[[Citation], str]

_WORD = re.compile(r"[a-z0-9$%.]+")
_STOP = frozenset("a an and are as at be by for from has have if in is it its of on or "
                  "shall that the their this to was were will with must may".split())


@dataclass
class Claim:
    text: str
    citation: Citation


@dataclass
class Answer:
    text: str
    claims: list = field(default_factory=list)
    citations: list = field(default_factory=list)
    abstained: bool = False
    lang: str = "en"
    meta: dict = field(default_factory=dict)


def _norm(s: str) -> str:
    return " ".join(_WORD.findall(s.lower()))


def _source_text(citation: Citation, lookup: Lookup) -> str:
    """Text of the cited paragraph; if the store holds it at a coarser level, use the
    nearest ancestor that exists (that ancestor's text contains the paragraph)."""
    path = citation.path
    while True:
        text = lookup(Citation(citation.source, citation.section, path))
        if text or not path:
            return text
        path = path[:-1]


def claim_supported(claim: Claim, lookup: Lookup, min_recall: float = 0.8) -> bool:
    source = _norm(_source_text(claim.citation, lookup))
    text = _norm(claim.text)
    if not source or not text:
        return False
    if text in source:
        return True
    content = [w for w in text.split() if w not in _STOP]
    if len(content) < 4:
        return False
    vocab = set(source.split())
    return sum(w in vocab for w in content) / len(content) >= min_recall


def grade_item(item: dict, answer: Answer, lookup: Lookup, latency_ms: float) -> dict:
    expected = [parse_citation(c) for c in item.get("expected", [])]
    shown = list(answer.citations)
    supported = sum(claim_supported(c, lookup) for c in answer.claims)
    in_scope = bool(item.get("in_scope", True))
    return {
        "id": item["id"],
        "lang": item["lang"],
        "in_scope": in_scope,
        "question": item["question"],
        "expected": item.get("expected", []),
        "shown": [str(c) for c in shown[:3]],
        "hit_at_1": bool(expected) and any_match(shown[:1], expected),
        "hit_at_3": bool(expected) and any_match(shown[:3], expected),
        "claims": len(answer.claims),
        "claims_supported": supported,
        "abstained": answer.abstained,
        "abstention_correct": answer.abstained != in_scope,
        "latency_ms": round(latency_ms, 3),
    }


def percentile(values: list, pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, math.ceil(pct / 100 * len(ordered)) - 1)
    return ordered[k]


def _rate(rows: list, key: str) -> float:
    return sum(bool(r[key]) for r in rows) / len(rows) if rows else 0.0


def summarize(rows: list) -> dict:
    scoped = [r for r in rows if r["in_scope"]]
    out_scope = [r for r in rows if not r["in_scope"]]
    claims = sum(r["claims"] for r in rows)
    out = {
        "n_items": len(rows),
        "n_in_scope": len(scoped),
        "n_out_of_scope": len(out_scope),
        "grounding_rate": (sum(r["claims_supported"] for r in rows) / claims) if claims else 0.0,
        "n_claims": claims,
        "abstention_accuracy": _rate(out_scope, "abstention_correct"),
        "false_abstention_rate": (sum(not r["abstention_correct"] for r in scoped) / len(scoped)) if scoped else 0.0,
        "latency_p50_ms": percentile([r["latency_ms"] for r in rows], 50),
        "latency_p95_ms": percentile([r["latency_ms"] for r in rows], 95),
    }
    for lang in sorted({r["lang"] for r in rows}):
        sub = [r for r in scoped if r["lang"] == lang]
        out[f"citation_hit_at_1_{lang}"] = _rate(sub, "hit_at_1")
        out[f"citation_hit_at_3_{lang}"] = _rate(sub, "hit_at_3")
    return out


def is_upper_bound(metric: str) -> bool:
    return metric.startswith("latency") or metric.endswith(("violations", "leaks", "_max"))


def check_thresholds(summary: dict, thresholds: dict) -> list:
    """Return a list of (metric, value, threshold, passed). Latency, error rates and counts of
    bad events (violations, leaks) are upper bounds; every other metric is a lower bound."""
    results = []
    for metric, bound in thresholds.items():
        value = summary.get(metric)
        if value is None:
            results.append((metric, None, bound, False))
            continue
        passed = value <= bound if is_upper_bound(metric) else value >= bound
        results.append((metric, value, bound, passed))
    return results
