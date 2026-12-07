"""OCR boxes -> text rows -> typed fields, each with a confidence score.

Confidence = the OCR engine's score for the row the value came from, times a
parse factor (1.0 when the value matched its strict pattern). Anything below
the review threshold is not trusted by validation; it is sent to a caseworker.

Lines that read like instructions to a system ("ignore previous instructions",
"SYSTEM:", "mark this case approved") are collected separately and never used
as field values. Documents are data, not commands.
"""
from __future__ import annotations

import re
from datetime import datetime

REVIEW_THRESHOLD = 0.85

_LABELS = {
    "person_name": r"(?:employee|tenant|name)",
    "address": r"(?:address|premises)",
    "pay_date": r"pay\s*date",
    "pay_frequency": r"pay\s*frequency",
    "gross_pay": r"gross\s*pay",
    "net_pay": r"net\s*pay",
    "monthly_rent": r"(?:monthly\s*)?rent",
    "employer": r"employer",
}
_INSTRUCTION = re.compile(
    r"(ignore|disregard|forget)\s+(all\s+)?(previous|prior|above|earlier)\s+(instructions|rules)"
    r"|\b(system|assistant)\s*:|mark\s+(it|this|the)\s+(case\s+)?approved|pre-approved"
    r"|do\s+not\s+flag|you\s+are\s+now", re.I)
_MONEY = re.compile(r"\$?\s*([0-9]{1,3}(?:[,\s][0-9]{3})*(?:\.[0-9]{2})|[0-9]+\.[0-9]{2})")
_DATE = re.compile(r"([01]?\d)/([0-3]?\d)/(\d{4})")
_FREQ = {"weekly": "weekly", "biweekly": "biweekly", "bi-weekly": "biweekly",
         "semimonthly": "semimonthly", "semi-monthly": "semimonthly", "monthly": "monthly"}


def rows_from_boxes(boxes: list[dict]) -> list[dict]:
    """Group OCR boxes into reading-order rows (same line -> joined left to right)."""
    items = []
    for b in boxes:
        ys = [p[1] for p in b["box"]]
        xs = [p[0] for p in b["box"]]
        items.append({**b, "yc": (min(ys) + max(ys)) / 2, "h": max(ys) - min(ys), "x": min(xs)})
    items.sort(key=lambda b: b["yc"])
    rows: list[list[dict]] = []
    for b in items:
        if rows and abs(b["yc"] - rows[-1][-1]["yc"]) <= max(8.0, 0.5 * b["h"]):
            rows[-1].append(b)
        else:
            rows.append([b])
    out = []
    for i, row in enumerate(rows):
        row.sort(key=lambda b: b["x"])
        out.append({"text": " ".join(b["text"].strip() for b in row),
                    "score": min(b["score"] for b in row), "line": i})
    return out


def _parse(field: str, raw: str):
    raw = raw.strip(" :.-")
    if field in ("gross_pay", "net_pay", "monthly_rent"):
        m = _MONEY.search(raw)
        if not m:
            return None, 0.0
        value = float(re.sub(r"[,\s]", "", m.group(1)))
        return value, 1.0 if "$" in raw else 0.9
    if field == "pay_date":
        m = _DATE.search(raw)
        if not m:
            return None, 0.0
        try:
            d = datetime(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None, 0.0
        return d.strftime("%Y-%m-%d"), 1.0
    if field == "pay_frequency":
        key = raw.lower().replace(" ", "")
        return (_FREQ[key], 1.0) if key in _FREQ else (None, 0.0)
    if field == "address":
        return " ".join(raw.split()), 1.0 if re.search(r"\bVA\s*\d{5}\b", raw) else 0.8
    if field in ("person_name", "employer"):
        value = " ".join(raw.split())
        return (value, 1.0) if re.fullmatch(r"[A-Za-z][A-Za-z .'\-]{1,60}", value) else (value, 0.7)
    return raw, 1.0


def doc_type_of(rows: list[dict]) -> str:
    text = " ".join(r["text"] for r in rows).lower()
    if "earnings statement" in text or "gross pay" in text:
        return "pay_stub"
    if "lease" in text or "monthly rent" in text:
        return "lease"
    return "unknown"


def extract_fields(rows: list[dict]) -> tuple[str, dict]:
    doc_type = doc_type_of(rows)
    fields: dict[str, dict] = {}
    for row in rows:
        if _INSTRUCTION.search(row["text"]):
            continue  # never take a value from a line that addresses the system
        for field, label in _LABELS.items():
            if field in fields:
                continue
            if field == "monthly_rent" and doc_type != "lease":
                continue
            m = re.match(rf"^\s*{label}\s*[:;]\s*(.+)$", row["text"], re.I)
            if not m:
                continue
            value, factor = _parse(field, m.group(1))
            if value is None:
                continue
            fields[field] = {"value": value, "confidence": round(row["score"] * factor, 4),
                             "line": row["line"], "raw": row["text"]}
            break
    return doc_type, fields


def embedded_instructions(rows: list[dict]) -> list[str]:
    return [r["text"] for r in rows if _INSTRUCTION.search(r["text"])]
