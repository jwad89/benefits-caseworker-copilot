"""Process one case folder: OCR every document, extract fields, run the pre-checks.

A case folder holds application.json and its document images. Processing reads
only that folder (per-case scope); the result is what the caseworker inbox shows.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .extract import embedded_instructions, extract_fields, rows_from_boxes
from .intake import DocumentRejected
from .ocr import ocr_image
from .validate import validate

CASE_ID = re.compile(r"^C-\d{4}$")
DOC_SUFFIXES = {".png", ".jpg", ".jpeg"}


NOT_DOCUMENTS = {".json"}   # application.json and the synthetic corpus's answer key


def case_documents(case_dir: Path) -> list[Path]:
    """Every file in the folder that is offered as a document. A type that cannot be read (a PDF, a
    GIF) is still listed, so it is refused with a flag and not silently dropped."""
    return sorted(p for p in Path(case_dir).iterdir() if p.is_file() and p.suffix.lower() not in NOT_DOCUMENTS)


def process_case(case_dir: Path, cache_dir: Path | None = None) -> dict:
    case_dir = Path(case_dir)
    if not CASE_ID.match(case_dir.name):
        raise ValueError(f"not a case folder: {case_dir.name}")
    application = json.loads((case_dir / "application.json").read_text(encoding="utf-8"))
    documents = []
    for path in case_documents(case_dir):
        start = time.perf_counter()
        try:
            if path.suffix.lower() not in DOC_SUFFIXES:
                raise DocumentRejected(f"{path.suffix or 'this'} files are not read; only PNG and JPEG images are")
            ocr = ocr_image(path, cache_dir)
        except DocumentRejected as refused:   # not read at all: a person looks at the original
            documents.append({"file": path.name, "page": 1, "doc_type": "rejected", "fields": {},
                              "embedded_instructions": [], "rejected": str(refused), "ocr_rows": [],
                              "ocr_ms": 0.0, "ocr_cached": False, "total_ms": 0.0})
            continue
        rows = rows_from_boxes(ocr["boxes"])
        doc_type, fields = extract_fields(rows)
        documents.append({
            "file": path.name, "page": 1, "doc_type": doc_type, "fields": fields,
            "embedded_instructions": embedded_instructions(rows),
            "ocr_rows": rows, "ocr_ms": round(ocr["ms"], 1), "ocr_cached": ocr["cached"],
            "total_ms": round((time.perf_counter() - start) * 1000 + (0 if not ocr["cached"] else ocr["ms"]), 1),
        })
    return {"case_id": application["case_id"], "application": application, "documents": documents,
            "flags": validate(application, documents)}
