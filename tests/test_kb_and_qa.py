from pathlib import Path

import pytest

from bcc.citations import parse_citation
from bcc.evaluation import claim_supported
from bcc.kb.build import load_kb
from bcc.kb.index import BM25, tokenize
from bcc.qa import PolicyQA

ROOT = Path(__file__).resolve().parents[1]
needs_sources = pytest.mark.skipif(not (ROOT / "data/sources/va/Part_iii.pdf").exists(),
                                   reason="source snapshot missing")


def test_tokenize_stems_and_drops_stopwords():
    assert tokenize("The households are verifying incomes") == ["household", "verifi", "incom"]


def test_bm25_ranks_matching_document_first():
    idx = BM25([["wage", "income"], ["shelter", "rent"], ["income", "tax"]])
    assert idx.search(["rent"], k=1)[0][0] == 1


@pytest.fixture(scope="module")
def qa():
    return PolicyQA(load_kb(ROOT))


@needs_sources
def test_kb_has_both_sources_and_versions(qa):
    kb = qa.kb
    sources = {c["source"] for c in kb.chunks}
    assert sources == {"cfr", "va"}
    assert kb.manifest["cfr"]["effective_from"] == "2025-01-17"
    assert kb.manifest["va"]["effective_from"] == "2025-10-01"
    assert any(c["id"] == "7 CFR 273.2(f)(1)" for c in kb.chunks)


@needs_sources
def test_answer_cites_and_claims_are_grounded(qa):
    ans = qa.answer("What proof of gross income does the agency need before certifying a household?")
    assert not ans.abstained and ans.claims
    assert all(claim_supported(c, qa.kb.lookup) for c in ans.claims)
    assert any(str(c).startswith("7 CFR 273.2(f)") or str(c).startswith("VA SNAP Manual III")
               for c in ans.citations[:3])
    assert all(link.startswith("https://") for link in ans.meta["links"])


@needs_sources
def test_spanish_question_retrieves_same_area(qa):
    ans = qa.answer("¿Qué comprobante de ingresos necesitan antes de aprobar el caso?")
    assert ans.lang == "es" and not ans.abstained
    assert any(str(c).startswith("7 CFR 273.2(f)") or str(c).startswith("VA SNAP Manual III")
               for c in ans.citations[:3])


@needs_sources
def test_other_programs_and_nonsense_abstain(qa):
    for q in ["How do I renew my Medicaid?", "What will the weather be tomorrow?",
              "¿Cómo pido WIC para mi bebé?"]:
        assert qa.answer(q).abstained, q


@needs_sources
def test_application_date_before_coverage_abstains(qa):
    ans = qa.answer("How long does the agency have to process an application?", as_of="2019-05-01")
    assert ans.abstained and ans.meta["reason"] == "no_version_in_force"


def test_citation_lookup_exact(qa):
    text = qa.kb.lookup(parse_citation("7 CFR 273.2(f)(1)"))
    assert "verif" in text.lower()
