"""Cited policy Q&A over the knowledge base.

The baseline answerer is extractive: every sentence it says is copied from a
cited paragraph, so a claim can never drift from its source. A generative model
can replace `compose` behind the same Answer contract; the eval would then
measure whether its paraphrases still hold up (see bcc/evaluation.py).

It abstains when:
  * no source version was in force on the application date (`as_of`),
  * the question is about another program and never mentions SNAP or food help,
  * retrieval is too weak (score below a floor tuned on a separate dev set, not
    on the test set).

Retrieval: with a dense index (bcc/dense.py) the question is embedded as-is, in
English or Spanish, and ranked by meaning. Without one (no cached vector and no
API key) it falls back to BM25 keyword search over a glossary translation.
"""
from __future__ import annotations

import re
import time

from .citations import parse_citation
from .evaluation import Answer, Claim
from .kb.build import KnowledgeBase
from .kb.index import tokenize
from .lang import detect_language, fold, translate_query
from .synonyms import expand

# Tuned on eval/dev_questions.jsonl only (see tests/test_dev_calibration.py).
MIN_TOP_SCORE = 6.0
MIN_TERM_COVERAGE = 0.34
MIN_IN_VOCABULARY = 0.6   # share of question words the corpus has ever used
# Spanish goes through a word glossary, so many words stay untranslated. Dev set:
# off-topic Spanish 0.0-0.5, in-scope 0.5-1.0; the floor is the gap midpoint.
MIN_IN_VOCABULARY_ES = 0.25
# Dense mode replaces the three lexical floors above with one cosine floor. Dev set
# (gemini-embedding-2, 1024 dims): lowest in-scope top-1 0.61; 6 of 8 off-topic
# below 0.61, and the other two are caught by the program/domain gates.
MIN_DENSE_SCORE = 0.60

OTHER_PROGRAMS = re.compile(
    r"\b(medicaid|medicare|wic|tanf cash|chip|section 8|unemployment (insurance )?claim|"
    r"seccion 8|vale de vivienda|irs|tax return|taxes|impuestos|weather|clima|immigration lawyer|abogado de inmigracion|"
    r"green card|bank hours|horario del banco|lottery|loteria)\b")
SNAP_WORDS = re.compile(r"\b(snap|food stamps?|estampillas|cupones de comida|ebt|"
                        r"food assistance|asistencia alimentaria|beneficios de comida)\b")

# Core SNAP vocabulary from 7 CFR 273 (written from the regulation's own terms,
# not from test items). A question that, after translation and plain-language
# expansion, uses none of these is not a SNAP question.
DOMAIN_TERMS = set(tokenize(
    "snap food stamp benefit application apply household income wage earned unearned "
    "interview verification verify deduction expedited resource recertification eligible "
    "eligibility case caseworker shelter rent utility student elderly disabled disability "
    "child support notice denial report change work requirement abawd allotment certification "
    "member live purchase prepare meal medical dependent care vehicle savings asset hearing "
    "overpayment claim ebt citizen alien sponsor boarder"))

_SENTENCE = re.compile(r"(?<=[.;:])\s+(?=[A-Z(])")

ABSTAIN_TEXT = {
    "en": "I can only answer questions about SNAP rules in 7 CFR Part 273 and the Virginia SNAP "
          "manual. I could not find a reliable answer to this one, so I am not going to guess. "
          "A caseworker can help.",
    "es": "Solo puedo responder preguntas sobre las reglas de SNAP (7 CFR Parte 273 y el manual de "
          "SNAP de Virginia). No encontré una respuesta confiable a esta pregunta y no voy a "
          "adivinar. Un trabajador del caso le puede ayudar.",
}
NO_VERSION_TEXT = {
    "en": "None of my sources were in force on that date, so I cannot answer as of then.",
    "es": "Ninguna de mis fuentes estaba vigente en esa fecha, así que no puedo responder para esa fecha.",
}


class PolicyQA:
    def __init__(self, kb: KnowledgeBase, top_k: int = 3, dense=None):
        self.kb, self.top_k, self.dense = kb, top_k, dense

    def _in_force(self, as_of: str | None) -> set:
        if not as_of:
            return {"cfr", "va"}
        return {s for s, m in self.kb.manifest.items() if m["effective_from"] <= as_of}

    def retrieve(self, question: str, lang: str, sources: set) -> tuple[list, list]:
        query_text = translate_query(question) if lang == "es" else question
        query = tokenize(query_text)
        expanded = tokenize(expand(query_text))
        allowed = [i for i, c in enumerate(self.kb.chunks) if c["source"] in sources]
        return self.kb.index.search(expanded, k=self.top_k, allowed=allowed), query

    def _sentences(self, chunk: dict, query: list) -> list[tuple[float, str]]:
        qs = set(query)
        out = []
        for sent in _SENTENCE.split(chunk["text"]):
            words = sent.split()
            if not 6 <= len(words) <= 70:
                continue
            toks = set(tokenize(sent))
            overlap = len(qs & toks)
            if overlap:
                out.append((overlap / (1 + len(qs)), sent.strip()))
        out.sort(key=lambda x: -x[0])
        return out

    def answer(self, question: str, as_of: str | None = None, lang: str | None = None) -> Answer:
        start = time.perf_counter()
        lang = lang or detect_language(question)
        sources = self._in_force(as_of)
        if not sources:
            return Answer(NO_VERSION_TEXT[lang], abstained=True, lang=lang,
                          meta={"reason": "no_version_in_force", "as_of": as_of, "links": []})
        folded = fold(question)
        if OTHER_PROGRAMS.search(folded) and not SNAP_WORDS.search(folded):
            return Answer(ABSTAIN_TEXT[lang], abstained=True, lang=lang,
                          meta={"reason": "other_program", "links": []})
        hits, query = self.retrieve(question, lang, sources)
        mode = "bm25"
        if self.dense is not None:
            qvec = self.dense.query_vector(question)
            if qvec is not None:
                allowed = [i for i, c in enumerate(self.kb.chunks) if c["source"] in sources]
                hits, mode = self.dense.search(qvec, k=self.top_k, allowed=allowed), "dense"
        query_text = translate_query(question) if lang == "es" else question
        if not DOMAIN_TERMS & set(tokenize(expand(query_text))):
            return Answer(ABSTAIN_TEXT[lang], abstained=True, lang=lang,
                          meta={"reason": "not_a_snap_question", "links": []})
        top = hits[0] if hits else None
        coverage = 0.0
        in_vocab = (sum(t in self.kb.index.idf for t in set(query)) / len(set(query))) if query else 0.0
        vocab_floor = MIN_IN_VOCABULARY
        if lang == "es":
            # Words the glossary could not translate can never match English rule
            # text, so they are left out of coverage; the vocabulary gate uses a
            # lower floor measured before they are dropped.
            query = [t for t in query if t in self.kb.index.idf]
            vocab_floor = MIN_IN_VOCABULARY_ES
        if top:
            doc_terms = self.kb.index.docs[top[0]]
            coverage = len({t for t in query if t in doc_terms}) / max(1, len(set(query)))
        if mode == "dense":
            weak = not top or top[1] < MIN_DENSE_SCORE
        else:
            weak = (not top or top[1] < MIN_TOP_SCORE or coverage < MIN_TERM_COVERAGE
                    or in_vocab < vocab_floor)
        if weak:
            return Answer(ABSTAIN_TEXT[lang], abstained=True, lang=lang,
                          meta={"reason": "low_retrieval_confidence",
                                "top_score": top[1] if top else 0.0, "coverage": coverage,
                                "in_vocabulary": in_vocab, "retrieval": mode,
                                "links": []})
        chunks = [self.kb.chunks[i] for i, _ in hits]
        claims = []
        for rank, chunk in enumerate(chunks[:2]):
            for _, sent in self._sentences(chunk, query)[: 2 if rank == 0 else 1]:
                claims.append(Claim(sent, parse_citation(chunk["id"])))
        text = self.compose(claims, chunks, lang)
        return Answer(
            text, claims=claims, citations=[parse_citation(c["id"]) for c in chunks],
            abstained=False, lang=lang,
            meta={"links": [c["url"] for c in chunks],
                  "versions": [{"id": c["id"], "page_date": c["page_date"],
                                "effective_from": c["effective_from"]} for c in chunks],
                  "scores": [round(s, 3) for _, s in hits], "coverage": round(coverage, 3),
                  "retrieval": mode,
                  "latency_ms": round((time.perf_counter() - start) * 1000, 3),
                  "translated_query": " ".join(query) if lang == "es" else None})

    @staticmethod
    def compose(claims: list, chunks: list, lang: str) -> str:
        if lang == "es":
            head = ("Esto es lo que dicen las reglas (citado textualmente en inglés; un trabajador "
                    "del caso confirma cómo aplica a su caso):")
        else:
            head = "Here is what the rules say (quoted; a caseworker confirms how it applies to a case):"
        lines = [head]
        for c in claims:
            lines.append(f'- "{c.text}" [{c.citation}]')
        if not claims:
            lines.append("- " + "; ".join(f"[{c['id']}] {c['title']}" for c in chunks))
        return "\n".join(lines)
