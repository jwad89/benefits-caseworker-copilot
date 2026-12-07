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
WEBHOOK_TOOLS = {"send_verification_code", "book_interview", "send_confirmation"}


class VoiceAgentAdapter(Protocol):
    def start_conversation(self) -> str: ...
    def user_message(self, conversation_id: str, text: str) -> dict: ...


class MockElevenLabsAdapter:
    def __init__(self, agent: ApplicantAgent):
        self.agent = agent
        self.sessions = {}
        self.network_calls = 0  # stays 0: this adapter never leaves the process

    def start_conversation(self) -> str:
        conversation_id = "conv_mock_" + secrets.token_hex(4)
        self.sessions[conversation_id] = self.agent.start()
        return conversation_id

    def user_message(self, conversation_id: str, text: str) -> dict:
        reply = self.agent.turn(self.sessions[conversation_id], text)
        calls = []
        for call in reply.tool_calls:
            name = call["name"]
            if name not in SYSTEM_TOOLS | WEBHOOK_TOOLS:
                raise ValueError(f"tool not declared on the agent: {name}")
            calls.append({"name": name, "type": "system" if name in SYSTEM_TOOLS else "webhook",
                          "params": call.get("params", {})})
        return {"conversation_id": conversation_id, "agent_response": reply.text,
                "action": reply.action, "tool_calls": calls}
