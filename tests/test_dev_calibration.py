"""Pins the abstain/answer behaviour on the DEV set (never the test set), so a later
change that silently loosens or tightens abstention shows up as a failing test."""
import json
from pathlib import Path

import pytest

from bcc.citations import any_match, parse_citation
from bcc.kb.build import load_kb
from bcc.qa import PolicyQA

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def dev():
    qa = PolicyQA(load_kb(ROOT))
    rows = [json.loads(l) for l in (ROOT / "eval/dev_questions.jsonl").read_text(encoding="utf-8").splitlines() if l]
    return [(r, qa.answer(r["question"])) for r in rows]


def test_dev_out_of_scope_mostly_abstains(dev):
    oos = [a for r, a in dev if not r["in_scope"]]
    assert sum(a.abstained for a in oos) >= 7


def test_dev_in_scope_hit_rate_floor(dev):
    ins = [(r, a) for r, a in dev if r["in_scope"]]
    hits = sum(any_match(a.citations[:3], [parse_citation(c) for c in r["expected"]]) for r, a in ins)
    assert hits >= 4
