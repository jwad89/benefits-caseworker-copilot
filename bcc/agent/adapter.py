"""Voice-agent adapter. The agent logic does not know which platform carries it.

`MockElevenLabsAdapter` speaks the shape of ElevenLabs Agents (checked against
the ElevenLabs docs on 2026-12-06): system tools `language_detection`,
`transfer_to_number` (with `client_message` / `agent_message`) and `end_call`,
and webhook ("server") tools for our own endpoints. It makes no network call.

A live adapter needs an ElevenLabs account, an agent, a phone number and paid
usage. None of that exists here; docs/GOING_LIVE.md lists what the account owner
would have to approve.
"""
from __future__ import annotations

import secrets
from typing import Protocol

from .service import ApplicantAgent

SYSTEM_TOOLS = {"language_detection", "transfer_to_number", "end_call"}
WEBHOOK_TOOLS = {"send_verification_code", "verify_identity", "case_status", "offer_interview_slots",
                 "book_interview", "send_confirmation"}
MAX_SESSIONS = 1000   # open conversations kept in memory; the oldest idle one is dropped past this


class UnknownConversation(KeyError):
    pass


class VoiceAgentAdapter(Protocol):
    def start_conversation(self) -> str: ...
    def user_message(self, conversation_id: str, text: str) -> dict: ...
    def end_conversation(self, conversation_id: str) -> None: ...


class MockElevenLabsAdapter:
    def __init__(self, agent: ApplicantAgent, max_sessions: int = MAX_SESSIONS):
        self.agent = agent
        self.sessions = {}
        self.max_sessions = max_sessions
        self.network_calls = 0  # stays 0: this adapter never leaves the process

    def start_conversation(self) -> str:
        if len(self.sessions) >= self.max_sessions:   # bounded memory: drop the one idle longest
            oldest = min(self.sessions, key=lambda c: self.sessions[c].last_seen)
            self.end_conversation(oldest)
        conversation_id = "conv_mock_" + secrets.token_hex(16)   # 128 bits: not guessable
        self.sessions[conversation_id] = self.agent.start()
        return conversation_id

    def end_conversation(self, conversation_id: str) -> None:
        """Forget the conversation and whatever case it had verified."""
        session = self.sessions.pop(conversation_id, None)
        if session is not None:
            self.agent.audit.record("session_end", session=session.id)

    def user_message(self, conversation_id: str, text: str) -> dict:
        session = self.sessions.get(conversation_id)
        if session is None:
            raise UnknownConversation("unknown or ended conversation")
        reply = self.agent.turn(session, text)
        calls = []
        for call in reply.tool_calls:
            name = call["name"]
            if name not in SYSTEM_TOOLS | WEBHOOK_TOOLS:
                raise ValueError(f"tool not declared on the agent: {name}")
            calls.append({"name": name, "type": "system" if name in SYSTEM_TOOLS else "webhook",
                          "params": call.get("params", {})})
        return {"conversation_id": conversation_id, "agent_response": reply.text,
                "action": reply.action, "tool_calls": calls}
