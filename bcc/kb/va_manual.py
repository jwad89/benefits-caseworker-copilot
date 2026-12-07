"""Parse one Part of the Virginia SNAP Manual (Volume V) PDF into citable chunks.

Each Part opens with a table of contents listing chapters ("A. VERIFICATION")
and numbered items ("1. Mandatory Verification ..."). Only headings that appear
in that table are treated as structure; numbered lines elsewhere are ordinary
list text. Every page header carries a date ("10/24") and page number, which
becomes the chunk's version stamp and the #page= anchor of its link.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfReader

from ..citations import Citation

_HEADER = re.compile(r"^\s*(\d{1,2}/\d{2})\s+VOLUME\s+V,\s+PART\s+([IVXL]+),\s+PAGE\s+(\S+)", re.I)
_NOISE = re.compile(r"^\s*(VIRGINIA DEPARTMENT|OF SOCIAL SERVICES|TRANSMITTAL\s*#|PART [IVXL]+\s+[A-Z ]+$|CHAPTER\s+SUBJECT\s+PAGES)", re.I)
_TOC_CHAPTER = re.compile(r"^\s*([A-Z])\.\s+(.+?)\s+[\d\-–, ]+\s*$")
_TOC_ITEM = re.compile(r"^\s*(\d{1,2})\.\s+(.+?)\s+[\d\-–, ]+\s*$")
_HEAD_CHAPTER = re.compile(r"^\s*([A-Z])\.\s+(.+?)\s*$")
_HEAD_ITEM = re.compile(r"^\s*(\d{1,2})\.\s+(.+?)\s*$")
_CFR_REF = re.compile(r"7\s*CFR\s*(273\.\d+(?:\([A-Za-z0-9]+\))*)")


@dataclass
class ManualChunk:
    citation: Citation
    title: str
    page: int
    page_date: str
    url: str
    text: str = ""
    cfr_refs: list = field(default_factory=list)


_CONTINUES = re.compile(r"(,|;|\b(and|or|the|of|a|an|to|for|if|by|with|in))\s*$", re.I)


def _title_like(text: str) -> bool:
    """A numbered line reads like a heading, not the first line of a list sentence."""
    text = text.strip()
    return (3 <= len(text) <= 90 and text[0].isupper() and not _CONTINUES.search(text)
            and not text.endswith(".") and ". " not in text and len(text.split()) <= 14)


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())[:18]


def _pages(pdf: Path):
    for number, page in enumerate(PdfReader(str(pdf)).pages, start=1):
        lines = (page.extract_text() or "").splitlines()
        date, part, page_no = None, None, None
        for line in lines[:8]:
            m = _HEADER.match(line)
            if m:
                date, part, page_no = m.group(1), m.group(2), m.group(3)
                break
        yield number, date, part, page_no, lines


def parse_manual_part(pdf: str | Path) -> list[ManualChunk]:
    pdf = Path(pdf)
    pages = list(_pages(pdf))
    part = next((p for _, _, p, _, _ in pages if p), None)
    if part is None:
        raise ValueError(f"no Volume V page header found in {pdf}")

    # 1. table of contents: pages whose page number is roman ("i", "ii")
    toc: dict[str, dict] = {}
    current = None
    pending = ""  # a TOC item whose title wrapped before its page numbers
    for _, _, _, page_no, lines in pages:
        if not page_no or page_no.isdigit():
            continue
        for line in lines:
            if _NOISE.match(line) or _HEADER.match(line):
                continue
            if pending:
                line, pending = pending + " " + line.strip(), ""
            elif current and _HEAD_ITEM.match(line) and not _TOC_ITEM.match(line):
                pending = line.rstrip()
                continue
            m = _TOC_CHAPTER.match(line)
            if m:
                current = m.group(1)
                toc[current] = {"title": m.group(2), "items": {}}
                continue
            m = _TOC_ITEM.match(line)
            if m and current:
                toc[current]["items"][m.group(1)] = m.group(2)

    # 2. body: walk lines, open a chunk at each heading that matches the TOC
    chunks: list[ManualChunk] = []
    open_chunk: ManualChunk | None = None
    chapter = None
    # Chapters whose TOC lists no items: follow the printed numbers. A "1." after an
    # item opens a nested list that stays inside that item until the outer
    # numbering resumes (XI.F.3 holds its own 1-7 before XI.F.4 continues).
    next_untocd = 1
    next_sub = None
    for number, date, _, page_no, lines in pages:
        if not page_no or not page_no.isdigit():
            continue
        for line in lines:
            if _NOISE.match(line) or _HEADER.match(line):
                continue
            new = None
            m = _HEAD_CHAPTER.match(line)
            if m and m.group(1) in toc and _key(m.group(2)).startswith(_key(toc[m.group(1)]["title"])[:12]):
                chapter = m.group(1)
                next_untocd, next_sub = 1, None
                new = (Citation("va", part, (chapter,)), m.group(2))
            else:
                m = _HEAD_ITEM.match(line)
                items = toc[chapter]["items"] if chapter else {}
                if m and items and m.group(1) in items and _key(m.group(2)).startswith(_key(items[m.group(1)])[:12]):
                    new = (Citation("va", part, (chapter, m.group(1))), m.group(2))
                elif m and chapter and not items and _title_like(m.group(2)):
                    n = int(m.group(1))
                    if next_sub is not None and n == next_sub:
                        next_sub += 1          # nested list item: stays in the open chunk
                    elif n == next_untocd:
                        next_untocd, next_sub = n + 1, None
                        new = (Citation("va", part, (chapter, m.group(1))), m.group(2))
                    elif n == 1 and next_untocd > 1:
                        next_sub = 2           # a nested list begins inside the open item
            if new:
                citation, title = new
                open_chunk = ManualChunk(citation, title.strip(), number, date or "",
                                         citation.url("", number))
                open_chunk.cfr_refs = ["7 CFR " + r for r in _CFR_REF.findall(title)]
                chunks.append(open_chunk)
                continue
            if open_chunk is not None and line.strip():
                open_chunk.text += " " + line.strip()
    for c in chunks:
        c.text = " ".join(c.text.split())
    return chunks
