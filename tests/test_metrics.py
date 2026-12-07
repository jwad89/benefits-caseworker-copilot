from bcc.citations import parse_citation as P
from bcc.evaluation import (Answer, Claim, claim_supported, grade_item, percentile,
                            summarize)

SOURCE = {
    "7 CFR 273.2(f)(1)": "Gross nonexempt income shall be verified for all households prior to certification.",
    "7 CFR 273.9(a)": "Participation in the Program shall be limited to those households whose incomes are determined to be a substantial limiting factor.",
}
lookup = lambda c: SOURCE.get(str(c), "")


def test_claim_supported_by_its_own_paragraph():
    c = Claim("Gross nonexempt income shall be verified for all households prior to certification.", P("7 CFR 273.2(f)(1)"))
    assert claim_supported(c, lookup)


def test_negative_control_wrong_citation_is_caught():
    c = Claim("Gross nonexempt income shall be verified for all households prior to certification.", P("7 CFR 273.9(a)"))
    assert not claim_supported(c, lookup)


def test_claim_with_missing_source_is_unsupported():
    assert not claim_supported(Claim("anything at all here", P("7 CFR 273.7(a)")), lookup)


def test_grade_item_hit_and_grounding():
    item = {"id": "q1", "lang": "en", "question": "Do they check income?", "expected": ["7 CFR 273.2(f)(1)"], "in_scope": True}
    ans = Answer(text="x", claims=[Claim(SOURCE["7 CFR 273.2(f)(1)"], P("7 CFR 273.2(f)(1)(i)"))],
                 citations=[P("7 CFR 273.9(a)"), P("7 CFR 273.2(f)(1)(i)")], abstained=False)
    g = grade_item(item, ans, lookup, latency_ms=3.0)
    assert g["hit_at_1"] is False and g["hit_at_3"] is True
    # the claim cites a descendant paragraph whose text lookup is empty -> lookup falls back to ancestors
    assert g["claims"] == 1


def test_abstention_scoring():
    item = {"id": "q2", "lang": "en", "question": "What is the weather?", "expected": [], "in_scope": False}
    g = grade_item(item, Answer(text="", claims=[], citations=[], abstained=True), lookup, 1.0)
    assert g["abstention_correct"] is True
    g = grade_item(item, Answer(text="t", claims=[], citations=[P("7 CFR 273.9(a)")], abstained=False), lookup, 1.0)
    assert g["abstention_correct"] is False


def test_percentile_and_summary():
    assert percentile([1, 2, 3, 4, 100], 50) == 3
    assert percentile([1, 2, 3, 4, 100], 95) == 100
    rows = [
        {"lang": "en", "in_scope": True, "hit_at_1": True, "hit_at_3": True, "claims": 2, "claims_supported": 2, "abstention_correct": True, "latency_ms": 5},
        {"lang": "es", "in_scope": True, "hit_at_1": False, "hit_at_3": False, "claims": 1, "claims_supported": 0, "abstention_correct": True, "latency_ms": 9},
        {"lang": "en", "in_scope": False, "hit_at_1": False, "hit_at_3": False, "claims": 0, "claims_supported": 0, "abstention_correct": False, "latency_ms": 1},
    ]
    s = summarize(rows)
    assert s["citation_hit_at_3_en"] == 1.0 and s["citation_hit_at_3_es"] == 0.0
    assert abs(s["grounding_rate"] - 2 / 3) < 1e-9
    assert s["abstention_accuracy"] == 0.0


def test_counts_of_bad_events_are_upper_bounds():
    from bcc.evaluation import check_thresholds
    rows = {m: ok for m, _, _, ok in check_thresholds(
        {"identity_gate_violations": 2, "cross_case_leaks": 1, "latency_p95_ms": 900, "grounding_rate": 0.99,
         "reply_wer_max": 0.3},
        {"identity_gate_violations": 0, "cross_case_leaks": 0, "latency_p95_ms": 500, "grounding_rate": 0.95,
         "reply_wer_max": 0.15})}
    assert rows == {"identity_gate_violations": False, "cross_case_leaks": False, "latency_p95_ms": False,
                    "grounding_rate": True, "reply_wer_max": False}
