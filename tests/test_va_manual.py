from pathlib import Path

import pytest

from bcc.kb.va_manual import parse_manual_part

VA = Path(__file__).resolve().parents[1] / "data/sources/va"
pytestmark = pytest.mark.skipif(not (VA / "Part_iii.pdf").exists(), reason="source snapshot missing")


def _by_id(part):
    return {str(c.citation): c for c in parse_manual_part(VA / f"Part_{part}.pdf")}


def test_part_iii_chapters_and_toc_items_only():
    chunks = _by_id("iii")
    assert "VA SNAP Manual III.A.1" in chunks
    assert "Mandatory Verification" in chunks["VA SNAP Manual III.A.1"].title
    assert chunks["VA SNAP Manual III.A.1"].cfr_refs == ["7 CFR 273.2(f)"]
    assert "VA SNAP Manual III.C" in chunks
    # III.C's numbered lines are a list inside the chapter, not TOC items
    assert "VA SNAP Manual III.C.1" not in chunks
    assert {"VA SNAP Manual III.F.1", "VA SNAP Manual III.F.4"} <= set(chunks)


def test_part_xi_wages_text_page_and_date():
    chunks = _by_id("xi")
    wages = chunks["VA SNAP Manual XI.C.1"]
    assert "vacation pay" in wages.text.lower()
    assert wages.page == 3            # PDF page number, used in the #page= link
    assert wages.page_date == "10/24"  # the date printed in the page header
    assert wages.url.endswith("Part_xi.pdf#page=3")


def test_no_header_or_footer_noise_in_text():
    for c in _by_id("ii").values():
        assert "VIRGINIA DEPARTMENT" not in c.text
        assert "TRANSMITTAL #" not in c.text
