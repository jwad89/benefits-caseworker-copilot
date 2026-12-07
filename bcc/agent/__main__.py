"""Talk to the applicant assistant through the mock ElevenLabs adapter.

    python -m bcc.agent --demo     # three scripted conversations (English, Mexican tú, Rioplatense vos)
    python -m bcc.agent            # type your own messages; Ctrl+C or an empty line to stop

Synthetic cases only. Texts and emails go to an in-memory outbox; in this demo
the verification code is printed so you can type it back.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from .adapter import MockElevenLabsAdapter
from .service import ROOT, ApplicantAgent, CaseDirectory


def _agent(tmp: str) -> ApplicantAgent:
    cases = ROOT / "data/cases"
    if not any(cases.glob("C-*/application.json")):
        from ..docs.synth import make_corpus
        make_corpus(cases)
    return ApplicantAgent(CaseDirectory.synthetic(cases), Path(tmp) / "demo_audit.jsonl")


def _show(adapter, conv, text):
    out = adapter.user_message(conv, text)
    print(f"\n  person > {text}\n  agent  > " + out["agent_response"].replace("\n", "\n           "))
    for call in out["tool_calls"]:
        print(f"           [{call['type']} tool: {call['name']} {call['params']}]")
    return out


def demo() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        agent = _agent(tmp)
        adapter = MockElevenLabsAdapter(agent)
        case = agent.cases.get("C-1002")
        scripts = [
            ("English: status needs an identity check first", [
                "What's the status of case C-1002?", "CODE", "Can I book my interview?", "1"]),
            ("Mexican Spanish, tú, the person's own word 'chamba'", [
                "No tengo chamba y no me alcanza la lana, ¿cómo aplico?"]),
            ("Rioplatense Spanish, vos; then asks for a person", [
                "Che, ¿vos me podés ayudar a solicitar? No tengo laburo", "Quiero hablar con una persona"]),
        ]
        for title, lines in scripts:
            print(f"\n=== {title}")
            conv = adapter.start_conversation()
            for line in lines:
                if line == "CODE":
                    code = agent.outbox[-1]["code"]
                    print(f"\n  (demo: code {code} was 'texted' to the synthetic phone on file; "
                          f"synthetic birth date {case['dob']})")
                    line = f"{code}, born {case['dob']}"
                _show(adapter, conv, line)
        print(f"\nNetwork calls made: {adapter.network_calls}. Outbox (not delivered): {len(agent.outbox)} messages.")


def chat() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        agent = _agent(tmp)
        adapter = MockElevenLabsAdapter(agent)
        conv = adapter.start_conversation()
        print("Synthetic case ids: C-1001 to C-1016. Empty line to stop.")
        while True:
            try:
                text = input("\n  you > ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not text:
                break
            out = _show(adapter, conv, text)
            if out["action"] == "identity_required" and agent.outbox:
                pending = adapter.sessions[conv].pending_case
                case = agent.cases.get(pending) if pending else None
                if case:
                    print(f"           (demo: code {agent.outbox[-1]['code']}, birth date {case['dob']})")
            if out["action"] == "handoff":
                break


if __name__ == "__main__":
    demo() if "--demo" in sys.argv else chat()
