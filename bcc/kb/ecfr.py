"""Parse an eCFR full-text XML part into citable paragraphs.

eCFR marks paragraphs only by their leading text, "(a)", "(1)", "(i)", "(A)".
The level of a marker is not written down, so it is inferred:

  level 1  (a) (b) ...        lowercase letter
  level 2  (1) (2) ...        number
  level 3  (i) (ii) ...       lowercase roman
  level 4  (A) (B) ...        capital letter
  level 5  (1) (2) ...        number again (italic in print) below a capital

"(i)", "(v)", "(x)" can be a letter or a roman numeral. They are decided by what
the previous marker at each level was and, when both readings fit, by looking at
the next paragraph's marker: "(ii)" or "(A)" next means roman, anything else
means letter.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from defusedxml import ElementTree as ET

from ..citations import Citation

_LEAD = re.compile(r"^\(([A-Za-z0-9]{1,6})\)\s*")
# A second marker counts only right after the first, or after a short heading that
# ends in "." or an em dash: "(e) Interviews. (1) ..." / "(b) Special rules—(1) ...".
_INLINE_SECOND = re.compile(r"^((?:[A-Z][^().—]{0,120}[.—]|[^()]{0,240}?—)\s*|)\(([A-Za-z0-9]{1,6})\)\s*")
_ROMAN = re.compile(r"^(?=[ivxl]+$)l?x{0,3}(ix|iv|v?i{0,3})$")
_ROMANS = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii", "xiii",
           "xiv", "xv", "xvi", "xvii", "xviii", "xix", "xx", "xxi", "xxii", "xxiii", "xxiv",
           "xxv", "xxvi", "xxvii", "xxviii", "xxix", "xxx"]


@dataclass
class Paragraph:
    citation: Citation
    text: str
    section_title: str


def _is_roman(m: str) -> bool:
    return bool(m) and bool(_ROMAN.match(m))


def _next_roman(m: str) -> str | None:
    return _ROMANS[_ROMANS.index(m) + 1] if m in _ROMANS[:-1] else None


def _next_alpha(m: str | None) -> str:
    if m is None:
        return "a"
    if len(m) == 1 and m != "z":
        return chr(ord(m) + 1)
    return ""  # beyond z eCFR uses aa, bb...; treat as unknown


def _markers(text: str) -> tuple[list[str], str]:
    m = _LEAD.match(text)
    if not m:
        return [], text
    markers = [m.group(1)]
    rest = text[m.end():]
    m2 = _INLINE_SECOND.match(rest)
    if m2:
        markers.append(m2.group(2))
    return markers, text


def _level(marker: str, stack: list, lookahead: str | None) -> int:
    top = stack[-1][0] if stack else 0
    by_level = {lvl: mk for lvl, mk in stack}
    if marker.isdigit():
        if top >= 4 and (marker == "1" or by_level.get(5) and marker == str(int(by_level[5]) + 1)):
            return 5
        return 2
    if marker.isupper():
        return 4
    roman_ok = _is_roman(marker) and (
        (3 in by_level and marker == _next_roman(by_level[3])) or (marker == "i" and top >= 2))
    if top == 5 and marker == "i":
        return 6
    alpha_ok = len(marker) == 1 and marker == _next_alpha(by_level.get(1))
    if roman_ok and alpha_ok:
        nxt = _next_roman(marker)
        return 3 if lookahead in (nxt, "A") else 1
    if roman_ok:
        return 3
    if alpha_ok or len(marker) == 1 and not _is_roman(marker):
        return 1
    return 3 if _is_roman(marker) else 1


def assign_paths(paragraphs: list[str]) -> list[tuple[tuple, str]]:
    """Return (path, text) for each paragraph text, in order."""
    stack: list[tuple[int, str]] = []
    out = []
    firsts = [(_markers(p)[0] or [None])[0] for p in paragraphs]
    for idx, text in enumerate(paragraphs):
        markers, _ = _markers(text)
        for j, marker in enumerate(markers):
            if j + 1 < len(markers):
                lookahead = markers[j + 1]
            else:
                lookahead = next((f for f in firsts[idx + 1:idx + 2]), None)
            level = _level(marker, stack, lookahead)
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, marker))
        out.append((tuple(mk for _, mk in stack), text))
    return out


def _text(el) -> str:
    return " ".join("".join(el.itertext()).split())


def parse_part(xml_path: str | Path) -> list[Paragraph]:
    root = ET.parse(str(xml_path)).getroot()
    result: list[Paragraph] = []
    for div in root.iter("DIV8"):
        section = div.get("N")
        head = div.find("HEAD")
        title = _text(head) if head is not None else section
        blocks: list[str] = []
        for child in div:
            if child.tag in ("P", "FP"):
                blocks.append(_text(child))
            elif child.tag in ("TABLE", "DIV") or child.tag.startswith("GPOTABLE"):
                rows = [" | ".join(_text(c) for c in tr) for tr in child.iter("TR")]
                table = " ; ".join(r for r in rows if r.strip())
                if table and blocks:
                    blocks[-1] = blocks[-1] + " [table] " + table
                elif table:
                    blocks.append(table)
        for path, text in assign_paths([b for b in blocks if b]):
            result.append(Paragraph(Citation("cfr", section, path), text, title))
    return result
