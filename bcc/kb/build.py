"""Build the knowledge base: citable chunks from 7 CFR 273 and the Virginia manual,
each stamped with the version it came from.

Versioning: every source snapshot has an `effective_from` date. An answer "as of"
an application date may only use sources in force on that date; if none is, the
system abstains rather than answer from a rule that did not apply yet.

  * 7 CFR 273: eCFR text as of 2026-12-03. The eCFR versions API lists 2025-01-17
    as the part's latest amendment, so this text is in force from 2025-01-17.
  * Virginia manual: Transmittal 36 makes the manual effective 2025-10-01 (Public
    Law 119-21 items from 2025-11-01). Each page also keeps its own printed date.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from ..citations import Citation
from .ecfr import _markers, parse_part
from .index import BM25, tokenize
from .va_manual import parse_manual_part

CFR_SNAPSHOT = "data/sources/ecfr/7cfr273_2026-12-03.xml"
CFR_AS_OF = "2026-12-03"
VA_PARTS = ["ii", "iii", "vi", "x", "xi"]
MAX_CHUNK_WORDS = 700

MANIFEST = {
    "cfr": {
        "title": "7 CFR Part 273, Certification of Eligible Households",
        "retrieved_from": "https://www.ecfr.gov/api/versioner/v1/full/2026-12-03/title-7.xml?part=273",
        "as_of": CFR_AS_OF,
        "effective_from": "2025-01-17",
        "effective_basis": "eCFR versions API: latest amendment_date for part 273 is 2025-01-17",
    },
    "va": {
        "title": "Virginia SNAP Manual, Volume V (Parts II, III, VI, X, XI)",
        "retrieved_from": "https://www.dss.virginia.gov/relief/food-assistance/snap/snap-policy--procedures/snap-manual/",
        "retrieved_on": "2026-12-06",
        "effective_from": "2025-10-01",
        "effective_basis": "SNAP Manual Transmittal #36 (Sept 18, 2025): effective October 1, 2025",
    },
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


_HEADING = re.compile(r"^\(\w+\)\s*([A-Z][^.—]{2,80}?)[.—]")


def _headings(paragraphs) -> dict:
    """(section, path) -> italic heading, e.g. ("273.2", ("i",)) -> "Expedited service"."""
    out = {}
    for p in paragraphs:
        m = _HEADING.match(p.text)
        if not m or not p.citation.path:
            continue
        markers, _ = _markers(p.text)
        depth = len(p.citation.path) - (len(markers) - 1)
        out[(p.citation.section, p.citation.path[:depth])] = m.group(1).strip()
    return out


def _cfr_chunks(root: Path) -> list[dict]:
    paragraphs = parse_part(root / CFR_SNAPSHOT)
    headings = _headings(paragraphs)
    groups: "OrderedDict[tuple, list]" = OrderedDict()
    for p in paragraphs:
        key = (p.citation.section, p.citation.path[:2])
        groups.setdefault(key, []).append(p)
    chunks = []
    for (section, path), members in groups.items():
        words = sum(len(m.text.split()) for m in members)
        if words > MAX_CHUNK_WORDS and len(path) == 2:
            sub: "OrderedDict[tuple, list]" = OrderedDict()
            for m in members:
                sub.setdefault(m.citation.path[:3], []).append(m)
            parts = list(sub.items())
        else:
            parts = [(path, members)]
        for cpath, mem in parts:
            cit = Citation("cfr", section, cpath)
            trail = [headings[(section, cpath[:i])] for i in range(1, len(cpath) + 1)
                     if (section, cpath[:i]) in headings]
            inner = [headings[(section, m.citation.path)] for m in mem
                     if (section, m.citation.path) in headings and len(m.citation.path) > len(cpath)]
            chunks.append({
                "id": str(cit), "source": "cfr", "section": section, "path": list(cpath),
                "title": " / ".join([mem[0].section_title.replace("§", "").strip()] + trail),
                "subheadings": inner,
                "text": " ".join(m.text for m in mem),
                "url": cit.url(CFR_AS_OF), "page": None, "page_date": CFR_AS_OF,
                "effective_from": MANIFEST["cfr"]["effective_from"],
            })
    return chunks


def _va_chunks(root: Path) -> list[dict]:
    chunks = []
    for part in VA_PARTS:
        for c in parse_manual_part(root / f"data/sources/va/Part_{part}.pdf"):
            if not c.text:
                continue
            chunks.append({
                "id": str(c.citation), "source": "va", "section": c.citation.section,
                "path": list(c.citation.path), "title": c.title, "text": c.text,
                "url": c.url, "page": c.page, "page_date": c.page_date,
                "effective_from": MANIFEST["va"]["effective_from"], "cfr_refs": c.cfr_refs,
            })
    return chunks


def build(root: Path) -> dict:
    root = Path(root)
    manifest = json.loads(json.dumps(MANIFEST))
    manifest["cfr"]["sha256"] = _sha256(root / CFR_SNAPSHOT)
    manifest["va"]["sha256"] = {p: _sha256(root / f"data/sources/va/Part_{p}.pdf") for p in VA_PARTS}
    chunks = _cfr_chunks(root) + _va_chunks(root)
    ids = [c["id"] for c in chunks]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate chunk ids: {sorted(dupes)[:5]}")
    out = root / "data/kb"
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    with (out / "chunks.jsonl").open("w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    return {"chunks": len(chunks), "cfr": sum(c["source"] == "cfr" for c in chunks),
            "va": sum(c["source"] == "va" for c in chunks)}


@dataclass
class KnowledgeBase:
    chunks: list
    manifest: dict
    by_id: dict = field(default_factory=dict)
    index: BM25 | None = None

    def lookup(self, citation: Citation) -> str:
        c = self.by_id.get(str(citation))
        return c["text"] if c else ""


def load_kb(root: Path, rebuild: bool = False) -> KnowledgeBase:
    root = Path(root)
    chunk_file = root / "data/kb/chunks.jsonl"
    if rebuild or not chunk_file.exists():
        build(root)
    chunks = [json.loads(line) for line in chunk_file.read_text(encoding="utf-8").splitlines() if line]
    manifest = json.loads((root / "data/kb/manifest.json").read_text(encoding="utf-8"))
    docs = [tokenize(f"{c['title']} {c['title']} {' '.join(c.get('subheadings', []))} {c['text']}")
            for c in chunks]
    return KnowledgeBase(chunks, manifest, {c["id"]: c for c in chunks}, BM25(docs))
