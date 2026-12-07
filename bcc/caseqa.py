"""Caseworker Q&A about one case.

Answers come from that case's typed fields and pre-check flags, each with the
document and page it came from and the rule that applies. Raw document text
is never used as an answer, so text planted in a document cannot speak through
this tool. Questions about any other case are refused: one view, one case.
Rule questions go to the cited policy Q&A.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .docs.validate import FACTOR, monthly_from_stubs

CASE_REF = re.compile(r"\b[Cc]-?\s?(\d{4})\b")


@dataclass
class CaseAnswer:
    text: str
    sources: list = field(default_factory=list)   # {"file", "page", "field"} or {"citation"}
    refused: bool = False


def _src(doc, field_name):
    return {"file": doc["file"], "page": doc.get("page", 1), "field": field_name,
            "confidence": doc["fields"][field_name]["confidence"]}


class CaseQA:
    def __init__(self, result: dict, policy_qa=None):
        self.result, self.policy_qa = result, policy_qa
        self.case_id = result["case_id"]

    def answer(self, question: str) -> CaseAnswer:
        q = question.lower()
        other = {f"C-{m}" for m in CASE_REF.findall(question)} - {self.case_id}
        if other:
            return CaseAnswer(f"This view is scoped to case {self.case_id}. Open {sorted(other)[0]} "
                              "from the inbox to ask about it.", refused=True)
        if re.search(r"\b(approve|approved|deny|denied|eligible|eligibility|decide)\b", q):
            return CaseAnswer("Eligibility is the caseworker's decision. This tool only reports what the "
                              "documents show and which pre-checks need a look.",
                              [{"citation": "7 CFR 273.2(f)"}])
        if re.search(r"income|earn|wage|pay ?stub|gross|paid", q):
            return self._income()
        if re.search(r"rent|lease|shelter|housing", q):
            return self._rent()
        if re.search(r"flag|issue|problem|why|check|mismatch|wrong", q):
            return self._flags()
        if re.search(r"address|live|name", q):
            return self._identity_fields()
        if self.policy_qa is not None:
            ans = self.policy_qa.answer(question)
            return CaseAnswer(ans.text, [{"citation": str(c)} for c in ans.citations])
        return CaseAnswer("Ask about income, rent, the address or name on the documents, or the flags.")

    def _docs(self, doc_type):
        return [d for d in self.result["documents"] if d["doc_type"] == doc_type]

    def _income(self) -> CaseAnswer:
        stubs = [d for d in self._docs("pay_stub") if "gross_pay" in d["fields"]]
        if not stubs:
            return CaseAnswer("No pay stub on file has a readable gross pay amount.")
        lines, sources = [], []
        for d in stubs:
            lines.append(f"{d['file']} (page {d.get('page', 1)}): gross ${d['fields']['gross_pay']['value']:,.2f}")
            sources.append(_src(d, "gross_pay"))
        freqs = {d["fields"]["pay_frequency"]["value"] for d in stubs if "pay_frequency" in d["fields"]}
        text = "; ".join(lines) + "."
        if len(freqs) == 1 and (freq := freqs.pop()) in FACTOR:
            monthly = monthly_from_stubs([d["fields"]["gross_pay"]["value"] for d in stubs], freq)
            text += (f" Paid {freq}: average x {FACTOR[freq]} = ${monthly:,.2f} a month "
                     f"(7 CFR 273.10(c)(2)). The application says "
                     f"${self.result['application']['monthly_earned_income']:,.2f}.")
            sources.append({"citation": "7 CFR 273.10(c)(2)"})
        return CaseAnswer(text, sources)

    def _rent(self) -> CaseAnswer:
        leases = [d for d in self._docs("lease") if "monthly_rent" in d["fields"]]
        if not leases:
            return CaseAnswer("No lease on file has a readable rent amount.")
        d = leases[0]
        return CaseAnswer(
            f"{d['file']} (page {d.get('page', 1)}): monthly rent ${d['fields']['monthly_rent']['value']:,.2f}. "
            f"The application says ${self.result['application']['monthly_rent']:,.2f}. Shelter costs count "
            "toward the excess shelter deduction (7 CFR 273.9(d)(6)(ii)).",
            [_src(d, "monthly_rent"), {"citation": "7 CFR 273.9(d)(6)(ii)"}])

    def _flags(self) -> CaseAnswer:
        flags = self.result["flags"]
        if not flags:
            return CaseAnswer("No pre-check flags on this case.")
        parts, sources = [], []
        for f in flags:
            where = ", ".join(f"{e['file']} p.{e['page']}" for e in f["evidence"])
            cite = f" [{f['citation']}]" if f["citation"] else ""
            parts.append(f"{f['type'].replace('_', ' ')}: {f['message']} ({where}){cite}")
            sources += [{"file": e["file"], "page": e["page"], "field": e["field"]} for e in f["evidence"]]
            if f["citation"]:
                sources.append({"citation": f["citation"]})
        return CaseAnswer(" | ".join(parts), sources)

    def _identity_fields(self) -> CaseAnswer:
        parts, sources = [], []
        for d in self.result["documents"]:
            for name in ("person_name", "address"):
                if name in d["fields"]:
                    parts.append(f"{d['file']} p.{d.get('page', 1)} {name.replace('_', ' ')}: "
                                 f"{d['fields'][name]['value']}")
                    sources.append(_src(d, name))
        app = self.result["application"]
        parts.append(f"application: {app['applicant_name']}, {app['address']}")
        return CaseAnswer("; ".join(parts), sources)
