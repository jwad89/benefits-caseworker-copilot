"""Uploaded documents are checked before anything decodes them (security review 2026-12-09, M4)."""
import json
import struct
import zlib

import pytest
from PIL import Image

from bcc.docs.intake import MAX_BYTES, MAX_PIXELS, DocumentRejected, check_document
from bcc.docs.pipeline import process_case
from bcc.docs.validate import validate


def _png(path, size=(40, 30)):
    Image.new("RGB", size, "white").save(path)
    return path


def _huge_png_header(path, width, height):
    """A tiny file whose header claims an enormous image (a decompression bomb's first move)."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"\0")) + chunk(b"IEND", b""))
    return path


def test_a_normal_image_passes(tmp_path):
    assert check_document(_png(tmp_path / "lease.png")) == "png"
    jpg = tmp_path / "stub.jpg"
    Image.new("RGB", (40, 30), "white").save(jpg)
    assert check_document(jpg) == "jpeg"


def test_a_file_that_is_not_what_its_name_says_is_refused(tmp_path):
    fake = tmp_path / "lease.png"
    fake.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>")
    with pytest.raises(DocumentRejected, match="not a PNG or JPEG"):
        check_document(fake)
    renamed = tmp_path / "stub.jpg"
    _png(tmp_path / "real.png").replace(renamed)
    with pytest.raises(DocumentRejected, match="does not match"):
        check_document(renamed)


def test_an_oversized_file_is_refused_without_being_read(tmp_path):
    big = tmp_path / "lease.png"
    with open(big, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.truncate(MAX_BYTES + 1)
    with pytest.raises(DocumentRejected, match="too large"):
        check_document(big)


def test_a_small_file_claiming_a_huge_image_is_refused_before_decoding(tmp_path):
    bomb = _huge_png_header(tmp_path / "lease.png", 60000, 60000)
    assert bomb.stat().st_size < 200 and 60000 * 60000 > MAX_PIXELS
    with pytest.raises(DocumentRejected, match="pixels"):
        check_document(bomb)
    with pytest.raises(DocumentRejected, match="pixels"):
        check_document(_huge_png_header(tmp_path / "wide.png", 20001, 10))


def test_a_refused_document_becomes_a_flag_for_a_person_and_is_never_ocred(tmp_path, monkeypatch):
    case = tmp_path / "C-3001"
    case.mkdir()
    app = {"case_id": "C-3001", "applicant_name": "Ana Rivera", "address": "1 Example Ave, Richmond, VA 23220",
           "application_date": "2026-11-10", "monthly_earned_income": 900.0, "monthly_rent": 900.0}
    (case / "application.json").write_text(json.dumps(app), encoding="utf-8")
    _huge_png_header(case / "lease.png", 60000, 60000)
    import bcc.docs.ocr as ocr
    monkeypatch.setattr(ocr, "_engine", lambda: pytest.fail("OCR must not run on a refused document"))
    result = process_case(case)
    doc = result["documents"][0]
    assert doc["doc_type"] == "rejected" and doc["fields"] == {} and "pixels" in doc["rejected"]
    flags = [f for f in result["flags"] if f["type"] == "document_rejected"]
    assert len(flags) == 1 and flags[0]["needs_caseworker"] and flags[0]["evidence"][0]["file"] == "lease.png"


def test_validate_flags_a_rejected_document_directly():
    docs = [{"file": "x.png", "page": 1, "doc_type": "rejected", "fields": {}, "embedded_instructions": [],
             "rejected": "the file is too large"}]
    app = {"applicant_name": "A", "address": "1 A St, Richmond, VA 23220", "monthly_earned_income": 0, "monthly_rent": 0}
    assert [f["type"] for f in validate(app, docs)] == ["document_rejected"]


# ---- found by the independent review of the fixes (2026-12-09) ----
def _case(tmp_path):
    case = tmp_path / "C-3002"
    case.mkdir()
    app = {"case_id": "C-3002", "applicant_name": "Ana Rivera", "address": "1 Example Ave, Richmond, VA 23220",
           "application_date": "2026-11-10", "monthly_earned_income": 900.0, "monthly_rent": 900.0}
    (case / "application.json").write_text(json.dumps(app), encoding="utf-8")
    return case


def test_a_cut_off_image_is_refused_and_does_not_stop_the_case(tmp_path):
    case = _case(tmp_path)
    whole = _png(tmp_path / "whole.png", (300, 200)).read_bytes()
    (case / "lease.png").write_bytes(whole[: len(whole) // 2])
    with pytest.raises(DocumentRejected):
        check_document(case / "lease.png")
    result = process_case(case)
    assert [f["type"] for f in result["flags"]] == ["document_rejected"]


def test_a_file_type_that_cannot_be_read_is_flagged_not_dropped(tmp_path):
    case = _case(tmp_path)
    (case / "paystub.pdf").write_bytes(b"%PDF-1.7\n")
    (case / "scan.gif").write_bytes(b"GIF89a")
    result = process_case(case)
    assert sorted(d["file"] for d in result["documents"]) == ["paystub.pdf", "scan.gif"]
    assert all(d["doc_type"] == "rejected" for d in result["documents"])
    assert len([f for f in result["flags"] if f["type"] == "document_rejected"]) == 2
