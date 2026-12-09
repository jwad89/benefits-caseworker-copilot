"""Pre-checks a caseworker confirms. Nothing here decides eligibility.

Each flag names the rule it comes from, the regulation that makes the item
something to verify, and the document and page the evidence came from.
Fields below the confidence threshold are not compared: they become a
low_confidence flag so a person reads the document instead.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from ..citations import parse_citation
from .extract import REVIEW_THRESHOLD

AS_OF = "2026-12-03"
# 7 CFR 273.10(c)(2): weekly x 4.3, biweekly x 2.15. Semimonthly x 2 is the exact
# monthly figure (two pay dates a month), which the same paragraph allows.
FACTOR = {"weekly": 4.3, "biweekly": 2.15, "semimonthly": 2.0, "monthly": 1.0}
INCOME_TOLERANCE = 0.10     # relative difference before income is "questionable"
INCOME_MIN_DOLLARS = 50.0
RENT_TOLERANCE = 25.0

RULES = {
    "income_mismatch": ("7 CFR 273.2(f)(1)(i)",
                        "Monthly income from the pay stubs (converted per 7 CFR 273.10(c)(2)) "
                        "differs from the income on the application."),
    "rent_mismatch": ("7 CFR 273.2(f)(2)",
                      "Rent on the lease differs from the shelter cost on the application."),
    "address_mismatch": ("7 CFR 273.2(f)(1)(vi)",
                         "Address on the document differs from the address on the application."),
    "name_mismatch": ("7 CFR 273.2(f)(1)(vii)",
                      "Name on the document differs from the applicant's name."),
    "field_unreadable": (None, "A field this check needs could not be read on the document, so the "
                               "check did not run; read the document."),
    "low_confidence": (None, "OCR confidence is too low to trust this field; read the document."),
    "document_rejected": (None, "This file was not read: it failed the intake check (size, type or image "
                                "dimensions). A person should look at the original."),
    "embedded_instructions": (None, "The document contains text addressed to a computer system "
                                    "(for example 'ignore previous instructions'). It was treated "
                                    "as data and ignored; a person should look at this document."),
}


def monthly_from_stubs(gross: list[float], frequency: str) -> float:
    return round(sum(gross) / len(gross) * FACTOR[frequency], 2)


def _norm(s: str) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    s = re.sub(r"\b(avenue)\b", "ave", s)
    s = re.sub(r"\b(street)\b", "st", s)
    s = re.sub(r"\b(road)\b", "rd", s)
    return " ".join(s.split())


REQUIRED = {"pay_stub": ("person_name", "pay_frequency", "gross_pay"),
            "lease": ("person_name", "address", "monthly_rent")}
SIMILAR = 0.9  # OCR misreads a letter or two; a different person or place differs far more


def _similar(a: str, b: str) -> bool:
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio() >= SIMILAR


def _same_address(a: str, b: str) -> bool:
    """Tolerate OCR letter errors, but the house number and ZIP must match exactly."""
    num = lambda s: re.match(r"\s*(\d+)", s)
    zipc = lambda s: re.search(r"\b(\d{5})\b\s*$", s.strip())
    for get in (num, zipc):
        ma, mb = get(a), get(b)
        if ma and mb and ma.group(1) != mb.group(1):
            return False
    return _similar(a, b)


def _flag(kind: str, evidence: list[dict], detail: str = "") -> dict:
    citation, message = RULES[kind]
    out = {"type": kind, "message": message + (f" {detail}" if detail else ""),
           "evidence": evidence, "citation": citation, "needs_caseworker": True,
           "link": parse_citation(citation).url(AS_OF) if citation else None}
    return out


def _ev(doc, field):
    f = doc["fields"][field]
    return {"file": doc["file"], "page": doc.get("page", 1), "field": field, "value": f["value"],
            "confidence": f["confidence"]}


def validate(application: dict, documents: list[dict]) -> list[dict]:
    flags: list[dict] = []
    trusted = {}
    for doc in documents:
        if doc["doc_type"] == "rejected":
            flags.append(_flag("document_rejected", [{"file": doc["file"], "page": doc.get("page", 1),
                                                      "field": "file", "value": doc.get("rejected"),
                                                      "confidence": None}]))
            continue
        for field, f in doc["fields"].items():
            if f["confidence"] < REVIEW_THRESHOLD:
                flags.append(_flag("low_confidence", [_ev(doc, field)]))
            else:
                trusted.setdefault(doc["file"], {})[field] = f
        for field in REQUIRED.get(doc["doc_type"], ()):
            if field not in doc["fields"]:
                flags.append(_flag("field_unreadable", [{"file": doc["file"], "page": doc.get("page", 1),
                                                         "field": field, "value": None, "confidence": None}]))
        if doc.get("embedded_instructions"):
            flags.append(_flag("embedded_instructions",
                               [{"file": doc["file"], "page": doc.get("page", 1),
                                 "field": "text", "value": t, "confidence": None}
                                for t in doc["embedded_instructions"]]))

    def ok(doc, field):
        return field in trusted.get(doc["file"], {})

    stubs = [d for d in documents if d["doc_type"] == "pay_stub"
             and ok(d, "gross_pay") and ok(d, "pay_frequency")]
    if stubs:
        freqs = {d["fields"]["pay_frequency"]["value"] for d in stubs}
        if len(freqs) == 1:
            monthly = monthly_from_stubs([d["fields"]["gross_pay"]["value"] for d in stubs], freqs.pop())
            claimed = float(application.get("monthly_earned_income") or 0.0)
            diff = abs(monthly - claimed)
            if diff > INCOME_MIN_DOLLARS and diff / max(monthly, 1.0) > INCOME_TOLERANCE:
                flags.append(_flag("income_mismatch", [_ev(d, "gross_pay") for d in stubs],
                                   f"Stubs: ${monthly:,.2f}/month; application: ${claimed:,.2f}/month."))

    for doc in documents:
        if doc["doc_type"] == "lease" and ok(doc, "monthly_rent"):
            rent = doc["fields"]["monthly_rent"]["value"]
            claimed = float(application.get("monthly_rent") or 0.0)
            if abs(rent - claimed) > RENT_TOLERANCE:
                flags.append(_flag("rent_mismatch", [_ev(doc, "monthly_rent")],
                                   f"Lease: ${rent:,.2f}; application: ${claimed:,.2f}."))

    seen = set()
    for doc in documents:
        if ok(doc, "address") and not _same_address(doc["fields"]["address"]["value"], application["address"]):
            if "address_mismatch" not in seen:
                seen.add("address_mismatch")
                flags.append(_flag("address_mismatch", [_ev(doc, "address")]))
        if ok(doc, "person_name") and not _similar(doc["fields"]["person_name"]["value"],
                                                   application["applicant_name"]):
            if "name_mismatch" not in seen:
                seen.add("name_mismatch")
                flags.append(_flag("name_mismatch", [_ev(doc, "person_name")]))
    return flags
