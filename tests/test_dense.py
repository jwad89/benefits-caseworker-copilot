"""Dense retrieval: RRF, ranking, the BM25 fallback, and the dense confidence floor."""
import json
from pathlib import Path

import pytest

from bcc.citations import any_match, parse_citation
from bcc.dense import DenseIndex, load_dense, rrf
from bcc.kb.build import load_kb
from bcc.openrouter import OpenRouterClient
from bcc.qa import MIN_DENSE_SCORE, PolicyQA

ROOT = Path(__file__).resolve().parents[1]


def test_rrf_rewards_agreement_between_lists():
    fused = [d for d, _ in rrf([[1, 2, 3], [3, 1, 2]])]
    assert fused[0] == 1 and set(fused) == {1, 2, 3}


class FakeDense:
    """Stands in for DenseIndex: always ranks `order` first with score `score`."""
    def __init__(self, order, score=0.9, has_vector=True):
        self.order, self.score, self.has_vector = order, score, has_vector

    def query_vector(self, text):
        return [1.0] if self.has_vector else None

    def search(self, qvec, k=50, allowed=None):
        ids = [i for i in self.order if allowed is None or i in set(allowed)]
        return [(i, self.score - n * 0.01) for n, i in enumerate(ids[:k])]


@pytest.fixture(scope="module")
def kb():
    return load_kb(ROOT)


def _idx(kb, cid):
    return next(i for i, c in enumerate(kb.chunks) if c["id"] == cid)


def test_dense_ranking_drives_citations(kb):
    target = _idx(kb, "7 CFR 273.1(a)")
    qa = PolicyQA(kb, dense=FakeDense([target]))
    ans = qa.answer("I rent a room and buy my own groceries. Can I apply just for myself?")
    assert not ans.abstained
    assert str(ans.citations[0]) == "7 CFR 273.1(a)"
    assert ans.meta["retrieval"] == "dense"


def test_falls_back_to_bm25_when_no_query_vector(kb):
    target = _idx(kb, "7 CFR 273.1(a)")
    qa = PolicyQA(kb, dense=FakeDense([target], has_vector=False))
    ans = qa.answer("How is household income counted for SNAP?")
    assert ans.meta["retrieval"] == "bm25"


def test_dense_floor_abstains_on_weak_match(kb):
    qa = PolicyQA(kb, dense=FakeDense([0], score=MIN_DENSE_SCORE - 0.05))
    ans = qa.answer("How is household income counted for SNAP?")
    assert ans.abstained and ans.meta["reason"] == "low_retrieval_confidence"


def test_other_program_gate_still_applies_in_dense_mode(kb):
    qa = PolicyQA(kb, dense=FakeDense([0], score=0.99))
    assert qa.answer("How do I renew my Medicaid card?").abstained


def test_load_dense_returns_none_without_cache(kb, tmp_path):
    assert load_dense(kb, client=OpenRouterClient(api_key="", cache_dir=tmp_path)) is None


cached = pytest.mark.skipif(load_dense(load_kb(ROOT)) is None, reason="embedding cache not built")


@cached
def test_dev_set_with_committed_vectors():
    """Pins dense behaviour on the DEV set: committed vectors, no network."""
    kb = load_kb(ROOT)
    client = OpenRouterClient(api_key="", cache_dir=ROOT / "data/embeddings")  # offline
    qa = PolicyQA(kb, dense=load_dense(kb, client=client))
    rows = [json.loads(l) for l in (ROOT / "eval/dev_questions.jsonl").read_text(encoding="utf-8").splitlines() if l]
    res = [(r, qa.answer(r["question"])) for r in rows]
    assert all(a.meta.get("retrieval") != "bm25" for r, a in res if not a.abstained)
    assert sum(a.abstained for r, a in res if not r["in_scope"]) >= 7
    ins = [(r, a) for r, a in res if r["in_scope"]]
    assert sum(any_match(a.citations[:3], [parse_citation(c) for c in r["expected"]]) for r, a in ins) >= 6


def test_spanish_program_names_have_parity_with_english():
    from bcc.lang import fold
    from bcc.qa import OTHER_PROGRAMS
    for q in ("¿Cómo me apunto para la Sección 8?", "¿Dónde pido un vale de vivienda?",
              "¿Cuándo tengo que hacer la declaración de impuestos?"):
        assert OTHER_PROGRAMS.search(fold(q)), q


def test_embedding_cache_is_read_from_disk_once(tmp_path, monkeypatch):
    c = OpenRouterClient(api_key="", cache_dir=tmp_path)
    (tmp_path / "m.jsonl").write_text("", encoding="utf-8")
    reads = []
    real = type(tmp_path).read_text
    monkeypatch.setattr(type(tmp_path), "read_text", lambda self, *a, **k: reads.append(self) or real(self, *a, **k))
    for _ in range(5):
        c.cached_only("m", ["x"])
    assert len(reads) == 1


def test_arabic_question_is_answered_from_english_rules_with_an_arabic_frame(kb):
    target = _idx(kb, "7 CFR 273.1(a)")
    qa = PolicyQA(kb, dense=FakeDense([target]))
    ans = qa.answer("أنا مأجر أوضة في بيت مع ناس، بس بشتري أكلي وبطبخه لوحدي. ينفع أقدم لنفسي بس؟")
    assert ans.lang == "ar" and not ans.abstained and ans.meta["retrieval"] == "dense"
    assert str(ans.citations[0]) == "7 CFR 273.1(a)"
    assert ans.text.startswith("دي القواعد") and ans.claims          # quoted English sentences, Arabic frame
    cited = " ".join(c["text"] for c in kb.chunks)
    assert all(c.text in cited for c in ans.claims)                     # every quote is verbatim


def test_arabic_without_dense_retrieval_declines_instead_of_keyword_guessing(kb):
    qa = PolicyQA(kb, dense=FakeDense([0], has_vector=False))
    ans = qa.answer("أنا مأجر أوضة بس بشتري أكلي لوحدي. ينفع أقدم لنفسي بس؟")
    assert ans.abstained and ans.meta["reason"] == "no_dense_vector_for_arabic"
    assert "حضرتك" in ans.text or "موظف" in ans.text


def test_arabic_program_names_have_parity_with_english():
    from bcc.lang import fold
    from bcc.qa import OTHER_PROGRAMS
    for q in ("ازاي أجدد كارت الميديكيد؟", "عايز أقدم على الميديكير", "مواعيد البنك إيه؟",
              "أعمل إيه في الإقرار الضريبي؟", "الطقس هيبقى عامل إزاي؟", "محتاج محامي هجرة",
              "إمتى هاخد الجرين كارد؟", "إعانة البطالة بتنزل إمتى؟", "قد إيه الكاش من TANF؟"):
        assert OTHER_PROGRAMS.search(fold(q)), q
    qa = PolicyQA(load_kb(ROOT), dense=FakeDense([0], score=0.99))
    ans = qa.answer("ازاي أجدد كارت الميديكيد؟")
    assert ans.abstained and ans.lang == "ar" and ans.meta["reason"] == "other_program"
