from bcc.citations import Citation, parse_citation, citation_matches


def test_parse_cfr_paragraph():
    c = parse_citation("7 CFR 273.2(f)(1)(i)")
    assert c.source == "cfr" and c.section == "273.2" and c.path == ("f", "1", "i")
    assert str(c) == "7 CFR 273.2(f)(1)(i)"


def test_parse_va_manual():
    c = parse_citation("VA SNAP Manual XI.C.1")
    assert c.source == "va" and c.section == "XI" and c.path == ("C", "1")


def test_cfr_url_is_dated_paragraph_anchor():
    c = parse_citation("7 CFR 273.9(d)(6)")
    assert c.url("2026-12-03") == (
        "https://www.ecfr.gov/on/2026-12-03/title-7/section-273.9#p-273.9(d)(6)")


def test_match_ancestor_and_descendant():
    exp = parse_citation("7 CFR 273.2(f)(1)")
    assert citation_matches(parse_citation("7 CFR 273.2(f)(1)(i)"), exp)
    assert citation_matches(parse_citation("7 CFR 273.2(f)"), exp)


def test_no_match_bare_section_or_sibling_or_other_section():
    exp = parse_citation("7 CFR 273.2(f)(1)")
    assert not citation_matches(parse_citation("7 CFR 273.2"), exp)  # too vague to count
    assert not citation_matches(parse_citation("7 CFR 273.2(f)(2)"), exp)
    assert not citation_matches(parse_citation("7 CFR 273.9(f)(1)"), exp)
    assert not citation_matches(parse_citation("VA SNAP Manual II.F.1"), exp)


def test_unparseable_raises():
    import pytest
    with pytest.raises(ValueError):
        parse_citation("section 5 somewhere")
