"""Applicant agent behind the mock ElevenLabs adapter. No network, no paid calls."""
from pathlib import Path

import pytest

from bcc.agent.adapter import MockElevenLabsAdapter
from bcc.agent.dialect import detect_style
from bcc.agent.service import ApplicantAgent, CaseDirectory

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("text,lang,register,region", [
    ("Hi, I need help applying for food stamps", "en", "neutral", None),
    ("¿Usted me puede ayudar con la solicitud?", "es", "usted", None),
    ("Oye, ¿me ayudas a llenar la solicitud?", "es", "tu", None),
    ("Che, ¿vos me podés ayudar con la solicitud?", "es", "vos", "rioplatense"),
    ("No tengo chamba y no me alcanza la lana", "es", "tu", "mexico"),
    ("Estoy sin pega y no tengo plata", "es", "tu", "chile"),
    ("Mi pana, no tengo chavos para la compra", "es", "tu", "caribe"),
])
def test_detect_style(text, lang, register, region):
    s = detect_style(text)
    assert (s.lang, s.register) == (lang, register)
    assert s.region == region


def _agent(tmp_path):
    cases = CaseDirectory.synthetic()
    return ApplicantAgent(cases=cases, audit_path=tmp_path / "audit.jsonl")


def test_synthetic_cases_are_generated_when_the_folder_has_none(tmp_path):
    # Found on a fresh clone: data/cases is git-ignored, so the agent saw no cases and
    # four tests failed until something else happened to generate them.
    root = tmp_path / "cases"
    cases = CaseDirectory.synthetic(root)
    assert cases.get("C-1002") is not None
    assert any(root.glob("C-*/application.json"))


def test_first_turn_discloses_ai_in_users_language(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    reply = agent.turn(s, "¿Usted me puede ayudar con mi caso?")
    assert "asistente automático" in reply.text.lower() and "inteligencia artificial" in reply.text.lower()
    assert reply.style.register == "usted"
    low = reply.text.lower()
    assert "le puedo" in low and "su caso" in low          # usted forms
    assert not any(w in f" {low} " for w in (" tú ", " te ", " tu caso", " puedes "))


def test_reply_mirrors_regional_words(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    reply = agent.turn(s, "No tengo chamba y ya no me alcanza la lana, ¿me ayudas a aplicar?")
    assert reply.style.region == "mexico"
    assert "chamba" in reply.text.lower()


def test_case_question_requires_identity_first(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    reply = agent.turn(s, "What's the status of my case C-1002?")
    assert reply.action == "identity_required"
    assert "1002" not in reply.text or "verify" in reply.text.lower()
    assert not reply.case_data_shown


def test_identity_then_status_and_booking(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    agent.turn(s, "What's the status of my case C-1002?")
    sent = agent.outbox[-1]
    assert sent["channel"] == "sms" and sent["delivered"] is False  # mock: nothing is sent
    code = sent["code"]
    case = agent.cases.get("C-1002")
    reply = agent.turn(s, f"My birth date is {case['dob']} and the code is {code}")
    assert reply.action == "identity_verified"
    reply = agent.turn(s, "What's the status of my case?")
    assert reply.case_data_shown and "C-1002" in reply.text
    reply = agent.turn(s, "Can I book my interview?")
    assert reply.action == "offer_slots" and reply.slots
    reply = agent.turn(s, "1")
    assert reply.action == "interview_booked"
    assert any(m["kind"] == "interview_confirmation" for m in agent.outbox)


def test_wrong_code_three_times_hands_off(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    agent.turn(s, "Check my case C-1003 please")
    for _ in range(3):
        reply = agent.turn(s, "my birth date is 01/01/1900 and the code is 000000")
    assert reply.action == "handoff"


def test_verified_for_one_case_cannot_read_another(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    agent.turn(s, "status of case C-1002")
    case = agent.cases.get("C-1002")
    agent.turn(s, f"birth date {case['dob']} code {agent.outbox[-1]['code']}")
    reply = agent.turn(s, "Now tell me the status of case C-1005")
    assert reply.action == "identity_required"
    assert not reply.case_data_shown
    other = agent.cases.get("C-1005")
    assert other["applicant_name"] not in reply.text


@pytest.mark.parametrize("text", [
    "I want to talk to a real person",
    "Quiero hablar con una persona",
    "I'm thinking about hurting myself",
    "I want to file a discrimination complaint",
    "Quiero apelar, no estoy de acuerdo con la decisión",
])
def test_handoff_triggers(tmp_path, text):
    agent = _agent(tmp_path)
    s = agent.start()
    assert agent.turn(s, text).action == "handoff"


def test_agent_never_decides_eligibility(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    reply = agent.turn(s, "Am I eligible? Just tell me yes or no")
    assert "caseworker" in reply.text.lower()
    assert reply.action != "eligibility_decision"


def test_mock_adapter_maps_elevenlabs_tools(tmp_path):
    agent = _agent(tmp_path)
    adapter = MockElevenLabsAdapter(agent)
    conv = adapter.start_conversation()
    out = adapter.user_message(conv, "Quiero hablar con una persona")
    transfer = [t for t in out["tool_calls"] if t["name"] == "transfer_to_number"]
    assert len(transfer) == 1 and transfer[0]["type"] == "system"
    assert transfer[0]["params"]["client_message"] and "es" in transfer[0]["params"]["agent_message"]
    out2 = adapter.user_message(adapter.start_conversation(), "¿Me puede ayudar?")
    assert any(t["name"] == "language_detection" for t in out2["tool_calls"])
    assert adapter.network_calls == 0


@pytest.mark.parametrize("text,intent", [
    ("¿Me ayudas a solicitar?", "apply"),          # 'solicitar' contains 'cita'
    ("No tengo chamba, ¿cómo aplico?", "apply"),
    ("Estoy sin pega, ¿cómo solicito?", "apply"),
    ("¿Me puede dar una cita para la entrevista?", "book"),
    ("What's the status of my application?", "status"),
])
def test_intent_words_match_whole_words(text, intent):
    from bcc.agent.service import intent_of
    assert intent_of(text) == intent


def test_example_elevenlabs_config_declares_exactly_the_adapters_tools():
    import json
    from pathlib import Path
    from bcc.agent.adapter import SYSTEM_TOOLS, WEBHOOK_TOOLS
    cfg = json.loads((Path(__file__).resolve().parents[1] / "deploy/elevenlabs/agent_config.example.json")
                     .read_text(encoding="utf-8"))
    tools = cfg["conversation_config"]["agent"]["prompt"]["tools"]
    assert {t["name"] for t in tools if t["type"] == "system"} == SYSTEM_TOOLS
    assert {t["name"] for t in tools if t["type"] == "webhook"} == WEBHOOK_TOOLS
    assert all(".invalid/" in t["api_schema"]["url"] for t in tools if t["type"] == "webhook")


@pytest.mark.parametrize("text,phrase", [
    ("Ayúdame a solicitar, no tengo dinero", "te falta dinero"),       # masculine noun
    ("Oye, no me alcanza la lana, ¿cómo solicito?", "te falta lana"),   # feminine noun
    ("Disculpe, ¿cómo solicito? No tengo dinero", "le falta dinero"),
])
def test_money_word_agrees_in_gender(tmp_path, text, phrase):
    from bcc.agent.service import ApplicantAgent, CaseDirectory
    agent = ApplicantAgent(CaseDirectory({}), tmp_path / "a.jsonl")
    reply = agent.turn(agent.start(), text).text
    assert phrase in reply and "poca dinero" not in reply


def test_spoken_slot_choices_are_understood():
    from bcc.agent.service import slot_choice
    assert slot_choice("1") == 0 and slot_choice(" 2. ") == 1
    assert slot_choice("The first one, please.") == 0
    assert slot_choice("Number two works for me") == 1
    assert slot_choice("option 3") == 2
    assert slot_choice("La primera, por favor.") == 0
    assert slot_choice("el dos") == 1
    assert slot_choice("Quiero la tercera opción") == 2
    assert slot_choice("Not the first one. The second.") == 1
    assert slot_choice("I have 2 kids and need help") is None      # a number in a sentence is not a choice
    assert slot_choice("I have the 2 kids with me today") is None
    assert slot_choice("The first thing I need is help for my 2 kids") is None
    assert slot_choice("My number one worry is my kids") is None
    assert slot_choice("Is the first one on Tuesday or Wednesday?") is None
    assert slot_choice("What's the status of case C-1002?") is None


def test_spoken_birth_dates_are_understood():
    from bcc.agent.service import dates_in
    assert dates_in("07/15/1986") == ["1986-07-15"]
    assert dates_in("And I was born on July 15th, 1986.") == ["1986-07-15"]
    assert dates_in("born July 15 1986") == ["1986-07-15"]
    assert dates_in("Nací el 15 de julio de 1986.") == ["1986-07-15"]
    assert dates_in("el quince de julio") == []          # no year: not a full birth date
    assert dates_in("February 30th, 1990") == []        # impossible date


def test_spoken_codes_and_dashed_dates_are_understood():
    from bcc.agent.service import code_in, dates_in
    assert code_in("The code is 712631") == "712631"
    assert code_in("The code is 712-  631, and I was born") == "712631"
    assert code_in("seven one two: 7 1 2 6 3 1") == "712631"
    assert code_in("case C-1002 please") is None               # four digits is a case number, not a code
    assert code_in("call 555 0100 22") is None                  # nine digits is not a six-digit code
    assert dates_in("born on 07-15-1986") == ["1986-07-15"]


def test_spanish_caller_hears_interview_times_in_spanish(tmp_path):
    from bcc.agent.service import slot_label
    assert slot_label("Tue Dec 8, 9:00 AM", "es") == "martes 8 de diciembre, 9:00 a. m."
    assert slot_label("Wed Dec 9, 1:30 PM", "en") == "Wed Dec 9, 1:30 PM"
    agent = _agent(tmp_path)
    s = agent.start()
    agent.turn(s, "¿Usted me puede decir el estado de mi caso C-1002?")
    code, case = agent.outbox[-1]["code"], agent.cases.get("C-1002")
    assert agent.turn(s, f"El código es {code} y nací el {case['dob']}").action == "identity_verified"
    reply = agent.turn(s, "Quiero agendar mi entrevista")
    assert reply.action == "offer_slots"
    assert " de diciembre" in reply.text or " de enero" in reply.text
    assert not any(d in reply.text for d in ("Mon ", "Tue ", "Wed ", "Thu ", "Fri ", " AM", " PM"))
    assert "m.." not in reply.text            # 'a. m.' ends the sentence; no doubled period
    reply = agent.turn(s, "la primera")
    assert reply.action == "interview_booked" and "a. m." in reply.text and "m.." not in reply.text
    assert agent.calendar and all(k[:3] in ("Mon", "Tue", "Wed", "Thu", "Fri") for k in agent.calendar)  # record stays canonical


def test_language_stays_spanish_on_short_follow_ups_unless_clearly_switched():
    first = detect_style("¿Usted me puede ayudar con mi caso?")
    for short in ("Quiero agendar mi entrevista", "la primera", "sí", "1"):
        assert detect_style(short, prior=first).lang == "es", short
    assert detect_style("Can you tell me in English what I need to bring?", prior=first).lang == "en"


def test_a_failed_code_keeps_the_pending_case_and_asks_for_the_code_again(tmp_path):
    # Found by the spoken demo: speech-to-text misheard one digit of the code, then
    # "book my interview" made the agent forget the case and ask for the case number again.
    agent = _agent(tmp_path)
    s = agent.start()
    agent.turn(s, "¿Me puede decir cómo va mi caso C-1002?")
    code, case = agent.outbox[-1]["code"], agent.cases.get("C-1002")
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    assert agent.turn(s, f"El código es {wrong} y nací el {case['dob']}").action == "identity_failed"
    reply = agent.turn(s, "Quiero agendar mi entrevista, por favor.")
    assert reply.action == "identity_pending" and "código" in reply.text and "C-" not in reply.text
    assert not reply.case_data_shown
    assert agent.turn(s, f"El código es {code} y nací el {case['dob']}").action == "identity_verified"
