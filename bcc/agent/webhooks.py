"""Server side of the hosted agent's webhook tools.

In the mock, the assistant's own code holds the identity gate. A hosted voice
agent puts a language model between the caller and the tools, and a model can
be talked into anything: "book an interview for case C-1007". So the gate must
not live in the prompt, and no tool may let the model name the case to act on.

`ToolGateway` is that server side, with no network code in it:

- Every call must carry the shared secret (proof the platform sent it).
- The session is found by the platform's own conversation id, which the
  platform fills in. The model never chooses it.
- The server keeps which case each conversation has proved. `case_status`,
  `offer_interview_slots`, `book_interview` and `send_confirmation` take no
  case argument at all, and any argument a tool does not declare is refused.
- The code and birth date are checked here, by `verify_identity`. The model
  only relays what the caller said; it is never told the right answer.
- The one place a case number is accepted is `send_verification_code`. That
  is a claim, not a key: it texts the phone already on file, within the
  per-case limits in `service.py`, and answers the same for an unknown case.

Nothing is deployed. docs/GOING_LIVE.md says what a deployment would need.
"""
from __future__ import annotations

import hmac
import re
import threading

from .service import ApplicantAgent, Session, slot_label

TOOL_ARGS = {
    "send_verification_code": {"case_number"},
    "verify_identity": {"code", "birth_date"},
    "case_status": set(),
    "offer_interview_slots": set(),
    "book_interview": {"slot"},
    "send_confirmation": {"channels"},
}
_CASE = re.compile(r"^C-[0-9]{4}$")
_CONVERSATION = re.compile(r"^[A-Za-z0-9_\-]{16,128}$")
_CODE = re.compile(r"^[0-9]{6}$")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
CHANNELS = {"sms", "email"}
MAX_CONVERSATIONS = 1000


class ToolRefused(Exception):
    """The call is not allowed. `reason` is safe to return to the platform; it carries no case data."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class ToolGateway:
    def __init__(self, agent: ApplicantAgent, secret: bytes | str, max_conversations: int = MAX_CONVERSATIONS):
        secret = secret.encode() if isinstance(secret, str) else secret
        if len(secret) < 32:
            raise ValueError("the webhook secret must be at least 32 bytes")
        self.agent, self._secret = agent, secret
        self._sessions: dict[str, Session] = {}
        self._max = max_conversations
        self._lock = threading.Lock()

    def _session(self, conversation_id: str) -> Session:
        if not isinstance(conversation_id, str) or not _CONVERSATION.fullmatch(conversation_id):
            raise ToolRefused("bad_conversation")
        with self._lock:
            s = self._sessions.get(conversation_id)
            if s is None:
                if len(self._sessions) >= self._max:   # bounded memory: drop the one idle longest
                    self._sessions.pop(min(self._sessions, key=lambda c: self._sessions[c].last_seen))
                s = self._sessions[conversation_id] = self.agent.start()
            return s

    def end(self, conversation_id: str) -> None:
        with self._lock:
            self._sessions.pop(conversation_id, None)

    def handle(self, tool: str, conversation_id: str, args: dict, presented_secret: bytes | str) -> dict:
        """Run one tool call. Raises ToolRefused; never returns case data to an unverified conversation."""
        presented = presented_secret.encode() if isinstance(presented_secret, str) else presented_secret
        if not isinstance(presented, bytes) or not hmac.compare_digest(presented, self._secret):
            raise ToolRefused("unauthorized")
        if not isinstance(tool, str) or tool not in TOOL_ARGS:
            raise ToolRefused("unknown_tool")
        if not isinstance(args, dict) or set(args) - TOOL_ARGS[tool]:
            # 'case_id' on book_interview lands here: the model cannot point a tool at a case.
            raise ToolRefused("unexpected_argument")
        if set(args) != TOOL_ARGS[tool]:
            raise ToolRefused("missing_argument")
        s = self._session(conversation_id)
        self.agent._expire(s)
        if s.style is None:   # the platform, not this server, speaks to the caller; replies here are data
            from .dialect import detect_style
            s.style = detect_style("hello")
        return getattr(self, "_" + tool)(s, args)

    # ----- identity -----
    def _send_verification_code(self, s: Session, args: dict) -> dict:
        case_number = args["case_number"]
        if not isinstance(case_number, str) or not _CASE.fullmatch(case_number):
            raise ToolRefused("bad_case_number")
        if s.ended:   # already handed to a person: no more texts from this conversation
            return {"status": "transfer_to_person"}
        reply = self.agent._start_identity(s, case_number)
        if reply.action == "handoff":
            return {"status": "transfer_to_person"}
        return {"status": "code_sent_if_case_exists"}   # the same for a real and an unknown case

    def _verify_identity(self, s: Session, args: dict) -> dict:
        code, born = args["code"], args["birth_date"]
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            raise ToolRefused("bad_code")
        if not isinstance(born, str) or not _DATE.fullmatch(born):
            raise ToolRefused("bad_birth_date")
        if not s.pending_case:
            raise ToolRefused("no_pending_check")
        reply = self.agent._check_identity(s, f"{born} {code}")
        if reply.action == "handoff":
            return {"verified": False, "status": "transfer_to_person"}
        return {"verified": reply.action == "identity_verified"}

    def _verified(self, s: Session) -> str:
        if s.verified_case is None or s.ended:
            self.agent.audit.record("tool_refused", session=s.id, reason="not_verified")
            raise ToolRefused("not_verified")
        return s.verified_case

    # ----- case data and actions: only the case this conversation proved -----
    def _case_status(self, s: Session, args: dict) -> dict:
        self._verified(s)
        reply = self.agent._status(s)
        return {"say": reply.text}

    def _offer_interview_slots(self, s: Session, args: dict) -> dict:
        self._verified(s)
        return {"slots": list(self.agent._offer_slots(s).slots)}

    def _book_interview(self, s: Session, args: dict) -> dict:
        self._verified(s)
        slot = args["slot"]
        if not isinstance(slot, str) or slot not in s.offered_slots:
            raise ToolRefused("slot_not_offered")
        reply = self.agent._book(s, s.offered_slots.index(slot))
        if reply.action != "interview_booked":   # someone else took it between the offer and now
            return {"booked": False, "slots": list(reply.slots)}
        return {"booked": True, "slot": slot, "say": slot_label(slot, s.style.lang)}

    def _send_confirmation(self, s: Session, args: dict) -> dict:
        case_id = self._verified(s)
        channels = args["channels"]
        if (not isinstance(channels, list) or not channels or not all(isinstance(c, str) for c in channels)
                or set(channels) - CHANNELS):
            raise ToolRefused("bad_channels")
        case = self.agent.cases.get(case_id)
        if not case or not case.get("interview"):
            raise ToolRefused("nothing_to_confirm")
        self.agent.audit.record("confirmation_requested", session=s.id, case=case_id, channels=sorted(set(channels)))
        return {"queued": sorted(set(channels))}
