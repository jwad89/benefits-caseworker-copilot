"""OCR with RapidOCR (ONNX models bundled with the package, runs offline).

Results are cached by the image's sha256 so the eval does not re-read
unchanged documents. The cache holds only what OCR returned for synthetic
test images.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from .intake import DocumentRejected, check_document

_ENGINE = None


def _engine():
    global _ENGINE
    if _ENGINE is None:
        from rapidocr import RapidOCR
        _ENGINE = RapidOCR()
    return _ENGINE


def ocr_image(path: Path, cache_dir: Path | None = None) -> dict:
    """-> {"boxes": [{"text", "score", "box"}], "ms": float, "cached": bool}"""
    path = Path(path)
    check_document(path)   # size, type and pixel limits before the bytes are read or decoded
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    cache = Path(cache_dir) / f"{digest}.json" if cache_dir else None
    if cache and cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8"))
        data["cached"] = True
        return data
    start = time.perf_counter()
    try:
        result = _engine()(str(path))
    except (OSError, ValueError, SyntaxError) as err:   # passed the header check but would not decode
        raise DocumentRejected("the image could not be decoded") from err
    ms = (time.perf_counter() - start) * 1000
    boxes = []
    if result is not None and result.txts:
        for text, score, box in zip(result.txts, result.scores, result.boxes):
            boxes.append({"text": text, "score": float(score),
                          "box": [[float(x), float(y)] for x, y in box]})
    data = {"boxes": boxes, "ms": ms, "sha256": digest}
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data), encoding="utf-8")
    data["cached"] = False
    return data
