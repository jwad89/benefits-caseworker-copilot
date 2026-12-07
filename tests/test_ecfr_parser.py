from pathlib import Path

import pytest

from bcc.kb.ecfr import assign_paths, parse_part

REAL = Path(__file__).resolve().parents[1] / "data/sources/ecfr/7cfr273_2026-12-03.xml"


def test_inline_second_marker_after_heading():
    paras = ["(b) Special household requirements—(1) Required combinations. Text.", "(i) Spouses;", "(ii) Children;"]
    assert [p for p, _ in assign_paths(paras)] == [("b", "1"), ("b", "1", "i"), ("b", "1", "ii")]


def test_letter_i_after_h_is_a_letter_not_roman():
    paras = ["(h) Eight.", "(1) One under h.", "(2) Two under h.", "(i) Ninth letter.", "(1) One under i."]
    assert [p for p, _ in assign_paths(paras)] == [("h",), ("h", "1"), ("h", "2"), ("i",), ("i", "1")]


def test_roman_i_under_number_when_followed_by_ii():
    paras = ["(h) Eight.", "(1) One.", "(i) Roman one.", "(ii) Roman two.", "(2) Two."]
    assert [p for p, _ in assign_paths(paras)] == [("h",), ("h", "1"), ("h", "1", "i"), ("h", "1", "ii"), ("h", "2")]


def test_capital_letters_nest_under_roman():
    paras = ["(a) A.", "(1) One.", "(i) Roman.", "(A) Cap.", "(B) Cap two.", "(ii) Roman two."]
    assert [p for p, _ in assign_paths(paras)][-3:] == [("a", "1", "i", "A"), ("a", "1", "i", "B"), ("a", "1", "ii")]


def test_unmarked_paragraph_continues_previous():
    paras = ["(a) A.", "continuation text without marker"]
    assert [p for p, _ in assign_paths(paras)] == [("a",), ("a",)]


@pytest.mark.skipif(not REAL.exists(), reason="source snapshot missing")
def test_real_part_273_known_paragraphs():
    paras = {str(p.citation): p for p in parse_part(REAL)}
    for cid in ["7 CFR 273.2(f)(1)(i)", "7 CFR 273.2(i)(1)", "7 CFR 273.9(d)(6)(ii)",
                "7 CFR 273.1(b)(1)(i)", "7 CFR 273.2(e)(1)", "7 CFR 273.8(b)"]:
        assert cid in paras, cid
    assert "verif" in paras["7 CFR 273.2(f)(1)(i)"].text.lower()
    sections = {p.citation.section for p in paras.values()}
    # 32 sections in the part; 273.19 and 273.22 are [Reserved] and carry no text
    assert len(sections) == 30 and not {"273.19", "273.22"} & sections
