"""Citations: parse, print, link and match legal citations.

Two sources are supported:
  * the federal rule, "7 CFR 273.2(f)(1)(i)"
  * the Virginia SNAP manual, "VA SNAP Manual XI.C.1" (Part, chapter letter, item)

Matching is deliberately strict: a predicted citation counts only if it is the
expected paragraph, an ancestor of it, or a descendant of it, AND it names at
least one paragraph level. A bare section ("7 CFR 273.2") is too vague to count.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

VA_MANUAL_BASE = "https://www.dss.virginia.gov/media/vdss/benefit-programs/documents/snap/snap-manual"

_CFR_RE = re.compile(r"^7 CFR (273\.\d+)((?:\([A-Za-z0-9]+\))*)$")
_VA_RE = re.compile(r"^VA SNAP Manual ([IVXL]+)((?:\.[A-Z0-9]+)*)$")


@dataclass(frozen=True)
class Citation:
    source: str          # "cfr" or "va"
    section: str         # "273.2" or "XI"
    path: tuple = ()     # ("f", "1", "i") or ("C", "1")

    def __str__(self) -> str:
        if self.source == "cfr":
            return "7 CFR " + self.section + "".join(f"({p})" for p in self.path)
        return "VA SNAP Manual " + self.section + "".join(f".{p}" for p in self.path)

    def url(self, as_of: str, page: int | None = None) -> str:
        """Link to the exact paragraph (CFR) or PDF page (Virginia manual)."""
        if self.source == "cfr":
            anchor = f"p-{self.section}" + "".join(f"({p})" for p in self.path)
            base = f"https://www.ecfr.gov/on/{as_of}/title-7/section-{self.section}"
            return base + (f"#{anchor}" if self.path else "")
        link = f"{VA_MANUAL_BASE}/Part_{self.section.lower()}.pdf"
        return link + (f"#page={page}" if page else "")


def parse_citation(text: str) -> Citation:
    text = " ".join(text.strip().split())
    m = _CFR_RE.match(text)
    if m:
        return Citation("cfr", m.group(1), tuple(re.findall(r"\(([A-Za-z0-9]+)\)", m.group(2))))
    m = _VA_RE.match(text)
    if m:
        return Citation("va", m.group(1), tuple(p for p in m.group(2).split(".") if p))
    raise ValueError(f"unparseable citation: {text!r}")


def citation_matches(predicted: Citation, expected: Citation) -> bool:
    if predicted.source != expected.source or predicted.section != expected.section:
        return False
    a, b = predicted.path, expected.path
    shorter = a if len(a) <= len(b) else b
    longer = b if shorter is a else a
    return len(shorter) >= 1 and longer[: len(shorter)] == shorter


def any_match(predicted: list[Citation], expected: list[Citation]) -> bool:
    return any(citation_matches(p, e) for p in predicted for e in expected)
