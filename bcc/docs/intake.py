"""Checks on a document file before anything decodes it.

Documents come from applicants, so the file is untrusted. Before OCR or the
browser sees it: the size is capped, the first bytes must be a PNG or JPEG and
agree with the file name, and the image size in the header must be within
limits. A small file can claim to be 60,000 x 60,000 pixels and exhaust memory
when decoded; that is refused from the header alone.

A refused document is not dropped. The pipeline turns it into a
`document_rejected` flag so a caseworker reads the original.

What this is not: a sandbox or a virus scan. A pilot runs the decoder in an
isolated worker with no network and scans uploads first (docs/GOING_LIVE.md).
"""
from __future__ import annotations

import warnings
from pathlib import Path

MAX_BYTES = 15 * 1024 * 1024      # a phone photo of a page is 2 to 8 MB
MAX_PIXELS = 40_000_000           # about 8K x 5K
MAX_SIDE = 12_000
_MAGIC = {b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpeg"}
_SUFFIX = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg"}


class DocumentRejected(ValueError):
    """The file was refused. The message is safe to show a caseworker."""


def check_document(path: Path) -> str:
    """-> 'png' or 'jpeg'. Raises DocumentRejected with the reason."""
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise DocumentRejected("not a regular file")
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise DocumentRejected(f"the file is too large ({size / 1e6:.0f} MB; the limit is {MAX_BYTES // 2**20} MB)")
    with open(path, "rb") as f:
        start = f.read(8)
    kind = next((k for magic, k in _MAGIC.items() if start.startswith(magic)), None)
    if kind is None:
        raise DocumentRejected("not a PNG or JPEG image")
    if _SUFFIX.get(path.suffix.lower()) != kind:
        raise DocumentRejected(f"the file is a {kind.upper()} but its name does not match")
    from PIL import Image
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as img:      # reads the header only; nothing is decoded yet
                width, height = img.size
                if width * height <= MAX_PIXELS and max(width, height) <= MAX_SIDE:
                    img.verify()               # walks the file without decoding pixels: catches a cut-off file
    except DocumentRejected:
        raise
    except Exception:                          # a damaged header, or Pillow's own bomb guard
        width = height = None
    if width is None:
        raise DocumentRejected("the image is damaged or cut off, or claims too many pixels")
    if width * height > MAX_PIXELS or max(width, height) > MAX_SIDE:
        raise DocumentRejected(f"the image claims too many pixels ({width} x {height})")
    return kind
