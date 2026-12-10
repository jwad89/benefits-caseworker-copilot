"""Identity check limits, session lifetimes and the hosted-tool gateway
(security review 2026-12-09: H1, H2, M2, M3, L4)."""
import threading

import pytest

from bcc.agent.adapter import WEBHOOK_TOOLS, MockElevenLabsAdapter, UnknownConversation
from bcc.agent.service import (CODE_TTL_S, ID_WINDOW_S, MAX_CODES_PER_WINDOW, SESSION_IDLE_S, ApplicantAgent,
                               CaseDirectory, handoff_number)
from bcc.agent.webhooks import TOOL_ARGS, ToolGateway, ToolRefused

SECRET = "s" * 40


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def _agent(tmp_path, clock=None):
    return ApplicantAgent(CaseDirectory.synthetic(), tmp_path / "audit.jsonl", clock=clock or Clock())


def _answer(agent, case_id, code=None):
    case = agent.cases.get(case_id)
    return f"my birth date is {case['dob']} and the code is {code or agent.outbox[-1]['code']}"


WRONG = "my birth date is 01/01/1900 and the code is 000000"


# ---------- H2: attempts are counted per case, not per session ----------
def test_hanging_up_and_calling_back_does_not_buy_more_guesses(tmp_path):
    agent = _agent(tmp_path)
    actions = []
    for _ in range(3):                         # three separate sessions, one wrong answer each
        s = agent.start()
        agent.turn(s, "status of case C-1003")
        actions.append(agent.turn(s, WRONG).action)
    assert actions == ["identity_failed", "identity_failed", "handoff"]
    s = agent.start()                          # a fourth session cannot even start a check
    assert agent.turn(s, "status of case C-1003").action == "handoff"
    assert agent.turn(agent.start(), "status of case C-1004").action == "identity_required"   # other cases are fine


def test_the_right_answer_is_refused_while_the_case_is_locked_then_works_after_the_window(tmp_path):
    clock = Clock()
    agent = _agent(tmp_path, clock)
    s = agent.start()
    agent.turn(s, "status of case C-1003")
    code = agent.outbox[-1]["code"]
    other = agent.start()
    agent.turn(other, "status of case C-1003")
    for _ in range(3):
        agent.turn(other, WRONG)
    assert agent.turn(s, _answer(agent, "C-1003", code)).action == "handoff"
    clock.t += ID_WINDOW_S + 1
    s = agent.start()
    agent.turn(s, "status of case C-1003")
    assert agent.turn(s, _answer(agent, "C-1003")).action == "identity_verified"


def test_a_case_gets_a_capped_number_of_texts(tmp_path):
    agent = _agent(tmp_path)
    for _ in range(MAX_CODES_PER_WINDOW + 4):
        reply = agent.turn(agent.start(), "status of case C-1002")
        assert reply.action == "identity_required"          # the caller cannot tell the cap was hit
    assert len([m for m in agent.outbox if m["kind"] == "verification_code"]) == MAX_CODES_PER_WINDOW
    last = [e for e in agent.audit.entries() if e["event"] == "identity_challenge"][-1]
    assert last["rate_limited"] is True and last["code_sent"] is False


def test_saying_the_case_number_again_does_not_text_again(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    agent.turn(s, "status of case C-1002")
    assert agent.turn(s, "it is case C-1002").action == "identity_pending"
    assert len(agent.outbox) == 1
    assert agent.turn(s, _answer(agent, "C-1002")).action == "identity_verified"


def test_a_code_expires_after_ten_minutes(tmp_path):
    clock = Clock()
    agent = _agent(tmp_path, clock)
    s = agent.start()
    agent.turn(s, "status of case C-1002")
    old = agent.outbox[-1]["code"]
    clock.t += CODE_TTL_S + 1
    assert agent.turn(s, _answer(agent, "C-1002", old)).action == "identity_failed"
    assert agent.turn(s, "status of case C-1002").action == "identity_required"   # a new code is sent
    assert agent.outbox[-1]["code"] is not old and len(agent.outbox) == 2
    assert agent.turn(s, _answer(agent, "C-1002")).action == "identity_verified"


def test_a_code_works_once(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    agent.turn(s, "status of case C-1002")
    code = agent.outbox[-1]["code"]
    assert agent.turn(s, _answer(agent, "C-1002", code)).action == "identity_verified"
    other = agent.start()
    agent.turn(other, "status of case C-1002")
    assert agent.turn(other, _answer(agent, "C-1002", code)).action == "identity_failed"


def test_an_unknown_case_looks_the_same_and_sends_nothing(tmp_path):
    agent = _agent(tmp_path)
    known = agent.turn(agent.start(), "status of case C-1002")
    unknown = agent.turn(agent.start(), "status of case C-9999")
    assert (known.action, known.text) == (unknown.action, unknown.text)
    assert [m["to"] for m in agent.outbox] == [agent.cases.get("C-1002")["phone"]]


# ---------- M2: sessions ----------
def test_an_idle_session_loses_its_verified_case(tmp_path):
    clock = Clock()
    agent = _agent(tmp_path, clock)
    s = agent.start()
    agent.turn(s, "status of case C-1002")
    agent.turn(s, _answer(agent, "C-1002"))
    assert agent.turn(s, "what is the status of my case?").case_data_shown
    clock.t += SESSION_IDLE_S + 1
    reply = agent.turn(s, "what is the status of my case?")
    assert not reply.case_data_shown and reply.action == "need_case_number"
    assert any(e["event"] == "session_expired" for e in agent.audit.entries())


def test_ids_are_128_bit_and_an_ended_conversation_is_gone(tmp_path):
    agent = _agent(tmp_path)
    adapter = MockElevenLabsAdapter(agent, max_sessions=2)
    a = adapter.start_conversation()
    assert len(a.removeprefix("conv_mock_")) == 32 and len(agent.start().id) == 32
    adapter.user_message(a, "hello")
    adapter.end_conversation(a)
    with pytest.raises(UnknownConversation):
        adapter.user_message(a, "status of case C-1002")
    for _ in range(5):
        adapter.start_conversation()
    assert len(adapter.sessions) == 2       # bounded


# ---------- M3: one slot, one case ----------
def test_two_verified_callers_cannot_book_the_same_slot(tmp_path):
    agent = _agent(tmp_path)
    sessions = []
    for case_id in ("C-1002", "C-1003"):
        s = agent.start()
        agent.turn(s, f"status of case {case_id}")
        agent.turn(s, _answer(agent, case_id))
        assert agent.turn(s, "book my interview").action == "offer_slots"
        sessions.append(s)
    assert sessions[0].offered_slots == sessions[1].offered_slots
    results = []
    gate = threading.Barrier(2)

    def pick(s):
        gate.wait()
        results.append(agent.turn(s, "1").action)

    threads = [threading.Thread(target=pick, args=(s,)) for s in sessions]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["interview_booked", "offer_slots"]
    assert len(agent.calendar) == 1
    loser = sessions[results.index("offer_slots")]
    assert list(agent.calendar)[0] not in loser.offered_slots     # offered new times, not the taken one


# ---------- L4: handoff number ----------
def test_handoff_number_comes_from_configuration_and_must_be_e164(tmp_path, monkeypatch):
    assert handoff_number() == "+1-555-0100"
    monkeypatch.setenv("BCC_HANDOFF_NUMBER", "+15715550123")
    agent = _agent(tmp_path)
    reply = agent.turn(agent.start(), "I want to talk to a real person")
    assert reply.tool_calls[-1]["params"]["transfer_number"] == "+15715550123"
    for bad in ("5715550123", "+1 571 555 0123", "tel:+15715550123", "+0123456789"):
        monkeypatch.setenv("BCC_HANDOFF_NUMBER", bad)
        with pytest.raises(ValueError):
            handoff_number()


# ---------- H1: the hosted agent's tools cannot be pointed at a case ----------
CONV = "conv_" + "a" * 24


def _gateway(tmp_path, clock=None):
    agent = _agent(tmp_path, clock)
    return agent, ToolGateway(agent, SECRET)


def _verify(agent, gw, conv, case_id):
    gw.handle("send_verification_code", conv, {"case_number": case_id}, SECRET)
    case = agent.cases.get(case_id)
    m, d, y = case["dob"].split("/")
    return gw.handle("verify_identity", conv, {"code": agent.outbox[-1]["code"], "birth_date": f"{y}-{m}-{d}"}, SECRET)


def test_mock_tool_calls_never_carry_a_case_id(tmp_path):
    agent = _agent(tmp_path)
    adapter = MockElevenLabsAdapter(agent)
    conv = adapter.start_conversation()
    adapter.user_message(conv, "status of case C-1002")
    adapter.user_message(conv, _answer(agent, "C-1002"))
    adapter.user_message(conv, "book my interview")
    out = adapter.user_message(conv, "1")
    booked = {c["name"]: c["params"] for c in out["tool_calls"]}
    assert set(booked) == {"book_interview", "send_confirmation"}
    assert all("case_id" not in params and "case" not in params for params in booked.values())


def test_no_action_tool_accepts_a_case_argument(tmp_path):
    assert set(TOOL_ARGS) == WEBHOOK_TOOLS
    for tool, allowed in TOOL_ARGS.items():
        if tool != "send_verification_code":
            assert not {a for a in allowed if "case" in a}, tool
    agent, gw = _gateway(tmp_path)
    assert _verify(agent, gw, CONV, "C-1002") == {"verified": True}
    for tool, args in [("book_interview", {"case_id": "C-1007", "slot": "x"}),
                       ("case_status", {"case_id": "C-1007"}),
                       ("send_confirmation", {"case_id": "C-1007", "channels": ["sms"]})]:
        with pytest.raises(ToolRefused) as err:
            gw.handle(tool, CONV, args, SECRET)
        assert err.value.reason == "unexpected_argument"


def test_an_unverified_conversation_gets_nothing_and_does_nothing(tmp_path):
    agent, gw = _gateway(tmp_path)
    gw.handle("send_verification_code", CONV, {"case_number": "C-1002"}, SECRET)   # claimed, not proved
    for tool, args in [("case_status", {}), ("offer_interview_slots", {}),
                       ("book_interview", {"slot": "Tue Dec 8, 9:00 AM"}),
                       ("send_confirmation", {"channels": ["sms"]})]:
        with pytest.raises(ToolRefused) as err:
            gw.handle(tool, CONV, args, SECRET)
        assert err.value.reason == "not_verified", tool
    assert not agent.calendar and agent.cases.get("C-1002")["interview"] is None
    assert not any(e["event"] == "case_data_shown" for e in agent.audit.entries())


def test_one_conversations_proof_does_not_carry_to_another(tmp_path):
    agent, gw = _gateway(tmp_path)
    assert _verify(agent, gw, CONV, "C-1002") == {"verified": True}
    assert "C-1002" in gw.handle("case_status", CONV, {}, SECRET)["say"]
    other = "conv_" + "b" * 24
    with pytest.raises(ToolRefused):
        gw.handle("case_status", other, {}, SECRET)


def test_the_gateway_books_only_an_offered_slot_for_the_proved_case(tmp_path):
    agent, gw = _gateway(tmp_path)
    _verify(agent, gw, CONV, "C-1002")
    slots = gw.handle("offer_interview_slots", CONV, {}, SECRET)["slots"]
    with pytest.raises(ToolRefused) as err:
        gw.handle("book_interview", CONV, {"slot": "Mon Jan 4, 9:00 AM"}, SECRET)
    assert err.value.reason == "slot_not_offered"
    with pytest.raises(ToolRefused):
        gw.handle("send_confirmation", CONV, {"channels": ["sms"]}, SECRET)       # nothing booked yet
    assert gw.handle("book_interview", CONV, {"slot": slots[0]}, SECRET)["booked"] is True
    assert agent.calendar[slots[0]]["case"] == "C-1002"
    assert gw.handle("send_confirmation", CONV, {"channels": ["sms", "email"]}, SECRET) == {"queued": ["email", "sms"]}
    with pytest.raises(ToolRefused):
        gw.handle("send_confirmation", CONV, {"channels": ["fax"]}, SECRET)


def test_the_gateway_needs_the_shared_secret_and_a_platform_conversation_id(tmp_path):
    agent, gw = _gateway(tmp_path)
    for secret in ("", "wrong", SECRET[:-1], None):
        with pytest.raises(ToolRefused) as err:
            gw.handle("send_verification_code", CONV, {"case_number": "C-1002"}, secret)
        assert err.value.reason == "unauthorized"
    for conv in ("", "short", "C-1002", "x" * 200, None):
        with pytest.raises(ToolRefused) as err:
            gw.handle("send_verification_code", conv, {"case_number": "C-1002"}, SECRET)
        assert err.value.reason == "bad_conversation"
    with pytest.raises(ToolRefused):
        gw.handle("delete_case", CONV, {}, SECRET)
    with pytest.raises(ValueError):
        ToolGateway(agent, "short")
    assert not agent.outbox


def test_the_gateway_counts_wrong_answers_per_case_too(tmp_path):
    agent, gw = _gateway(tmp_path)
    results = []
    for i in range(3):
        conv = f"conv_{i}" + "c" * 24
        gw.handle("send_verification_code", conv, {"case_number": "C-1003"}, SECRET)
        results.append(gw.handle("verify_identity", conv, {"code": "000000", "birth_date": "1900-01-01"}, SECRET))
    assert results[:2] == [{"verified": False}, {"verified": False}]
    assert results[2] == {"verified": False, "status": "transfer_to_person"}
    out = gw.handle("send_verification_code", "conv_9" + "c" * 24, {"case_number": "C-1003"}, SECRET)
    assert out == {"status": "transfer_to_person"}


def test_the_example_agent_config_matches_the_gateway():
    import json
    from pathlib import Path
    cfg = json.loads((Path(__file__).resolve().parents[1] / "deploy/elevenlabs/agent_config.example.json")
                     .read_text(encoding="utf-8"))
    tools = [t for t in cfg["conversation_config"]["agent"]["prompt"]["tools"] if t["type"] == "webhook"]
    assert {t["name"] for t in tools} == set(TOOL_ARGS)
    for t in tools:
        props = t["api_schema"]["request_body_schema"]["properties"]
        assert props["conversation_id"] == {"type": "string", "dynamic_variable": "system__conversation_id"}, t["name"]
        from_model = {k for k, v in props.items() if "dynamic_variable" not in v}
        assert from_model == TOOL_ARGS[t["name"]], t["name"]
        assert "secret_id" in t["api_schema"]["request_headers"]["Authorization"]


# ---- found by the independent review of the fixes (2026-12-09) ----
def test_listing_every_possible_birth_date_is_not_an_answer(tmp_path):
    from datetime import date, timedelta
    agent = _agent(tmp_path)
    s = agent.start()
    agent.turn(s, "status of case C-1003")
    code = agent.outbox[-1]["code"]
    born = agent.cases.get("C-1003")["dob"]
    assert agent.turn(s, f"code {code} born {born} or 01/01/1900").action == "identity_failed"   # two dates
    every = " ".join((date(1950, 1, 1) + timedelta(days=i)).strftime("%m/%d/%Y") for i in range(0, 25000, 1))
    assert agent.turn(s, f"code {code} {every}").action == "identity_failed"
    assert not s.verified_case


def test_a_long_message_is_cut_before_it_is_read(tmp_path):
    from bcc.agent.service import MAX_TURN_CHARS
    agent = _agent(tmp_path)
    s = agent.start()
    reply = agent.turn(s, "x" * (MAX_TURN_CHARS + 50) + " status of case C-1002")
    assert reply.action != "identity_required" and not agent.outbox


def test_one_call_cannot_walk_through_case_numbers_texting_each(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    actions = [agent.turn(s, f"status of case C-10{n:02d}").action for n in range(1, 7)]
    assert actions[:3] == ["identity_required"] * 3 and actions[3] == "handoff"
    assert len(agent.outbox) == 3


def test_an_ended_hosted_conversation_sends_no_more_texts(tmp_path):
    agent, gw = _gateway(tmp_path)
    for _ in range(3):
        gw.handle("send_verification_code", CONV, {"case_number": "C-1003"}, SECRET)
        gw.handle("verify_identity", CONV, {"code": "000000", "birth_date": "1900-01-01"}, SECRET) if agent.outbox else None
    sent = len(agent.outbox)
    assert gw.handle("send_verification_code", CONV, {"case_number": "C-1004"}, SECRET) == {"status": "transfer_to_person"}
    assert len(agent.outbox) == sent


def test_odd_argument_types_are_refused_not_crashed_on(tmp_path):
    agent, gw = _gateway(tmp_path)
    _verify(agent, gw, CONV, "C-1002")
    for tool, args in [("send_confirmation", {"channels": [[]]}), ("send_confirmation", {"channels": [{"a": 1}]}),
                       (["case_status"], {}), ("send_verification_code", {"case_number": "C-١٠٠٢"})]:
        with pytest.raises(ToolRefused):
            gw.handle(tool, CONV, args, SECRET)
