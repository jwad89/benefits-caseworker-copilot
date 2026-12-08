"""Egyptian Arabic (Masri) callers: detection, replies, parsing. No network."""
import re

import pytest

from bcc.agent.dialect import detect_style
from bcc.agent.service import ApplicantAgent, CaseDirectory, code_in, dates_in, intent_of, slot_choice, slot_label
from bcc.lang import detect_language, egyptian_markers, fold

# Second-person forms that mark the listener as male or female. Replies use حضرتك and
# impersonal phrasing instead, because the caller's gender is unknown.
GENDERED = re.compile(r"(?<!\w)(انت|انتي|إنت|إنتي|عايزه|عايزة|محتاجه|محتاجة|تقولي|تبعتي|ابعتي|اتصلي|تكملي)(?!\w)")


def _agent(tmp_path, cases=None):
    return ApplicantAgent(cases or CaseDirectory.synthetic(), tmp_path / "audit.jsonl")


def test_detects_arabic_script_even_with_english_program_names():
    assert detect_language("عايز أقدم على SNAP") == "ar"
    assert detect_language("لو سمحت، شيك الـSSI بتاعي بيتحسب دخل؟") == "ar"
    assert detect_language("How do I apply for SNAP?") == "en"
    assert detect_language("¿Cómo solicito los cupones?") == "es"


def test_fold_normalises_arabic_spelling_and_digits():
    assert fold("إزاي أقدّم") == fold("ازاي اقدم")
    assert fold("القضية") == fold("القضيه")
    assert fold("مستشفى") == fold("مستشفي")
    assert fold("الكود ٧١٢٦٣١") == "الكود 712631"


def test_egyptian_markers_separate_masri_from_formal_arabic():
    assert egyptian_markers("أنا عايز أعرف أقدم إزاي دلوقتي") >= 2
    assert egyptian_markers("أريد أن أعرف كيف أتقدم بطلب الآن") == 0


@pytest.mark.parametrize("text,region,term,word", [
    ("أنا مش لاقي شغل ومعيش فلوس خالص، أقدم إزاي؟", "egypt", "money_ar", "فلوس"),
    ("مفيش شغلانة والحال واقف، ممكن تساعدني أقدم؟", "egypt", "job_ar", "شغلانة"),
    ("عايزة أقدم على كوبونات الاكل عشان العيال", "egypt", "program_ar", "كوبونات الأكل"),
    ("السلام عليكم، أنا عايز أقدم على الفود ستامبس", "egypt", "program_ar", "فود ستامبس"),
    ("أريد التقديم على برنامج المساعدة الغذائية", None, None, None),
])
def test_detect_style_arabic(text, region, term, word):
    s = detect_style(text)
    assert (s.lang, s.register, s.key) == ("ar", "hadritak", "ar_eg")
    assert s.region == region
    if term:
        assert s.term(term) == word


def test_arabic_stays_arabic_on_short_follow_ups():
    first = detect_style("لو سمحت، القضية بتاعتي فيها إيه؟")
    for short in ("C-1004", "١", "الأول", "712631 15 يوليو 1986"):
        assert detect_style(short, prior=first).lang == "ar", short
    assert detect_style("Can you tell me in English what I need to bring?", prior=first).lang == "en"


@pytest.mark.parametrize("text,intent", [
    ("عايز أكلم حد بني آدم", "human"),
    ("لو سمحت وصلني بموظف", "human"),
    ("أنا مش عايز أعيش خلاص", "crisis"),
    ("اتعاملت بعنصرية في المكتب وعايز أقدم شكوى", "complaint"),
    ("أنا مش موافق على القرار وعايز أستأنف", "appeal"),
    ("أنا هستحق المساعدة ولا لأ؟", "eligibility"),
    ("احجزلي ميعاد المقابلة", "book"),
    ("القضية بتاعتي فيها إيه؟", "status"),
    ("عايز أقدم على سناب", "apply"),
])
def test_arabic_intents(text, intent):
    assert intent_of(text) == intent


def test_arabic_parsing_of_codes_dates_case_numbers_and_choices():
    assert code_in("الكود ٧١٢٦٣١") == "712631"
    assert dates_in("اتولدت يوم ١٥ يوليو ١٩٨٦") == ["1986-07-15"]
    assert dates_in("15 أغسطس سنة 1990") == ["1990-08-15"]
    assert slot_choice("الأول") == 0 and slot_choice("التاني لو سمحت") == 1
    assert slot_choice("رقم ٣") == 2 and slot_choice("التالت") == 2
    assert slot_choice("عندي ٢ عيال ومحتاج مساعدة") is None


def test_interview_times_are_said_the_egyptian_way():
    assert slot_label("Tue Dec 8, 9:00 AM", "ar") == "يوم التلات 8 ديسمبر، الساعة تسعة الصبح"
    assert slot_label("Wed Dec 9, 1:30 PM", "ar") == "يوم الأربع 9 ديسمبر، الساعة واحدة ونص الضهر"
    assert slot_label("Thu Dec 10, 4:00 PM", "ar") == "يوم الخميس 10 ديسمبر، الساعة أربعة العصر"


def test_every_reply_has_an_egyptian_arabic_version_without_gendered_address():
    from bcc.agent.service import HANDOFF_EXTRA, MESSAGES
    for key, variants in MESSAGES.items():
        assert "ar_eg" in variants, key
        assert not GENDERED.search(variants["ar_eg"]), key
    for reason, by_lang in HANDOFF_EXTRA.items():
        assert "ar" in by_lang and not GENDERED.search(by_lang["ar"]), reason


def test_arabic_call_end_to_end(tmp_path):
    agent = _agent(tmp_path)
    s = agent.start()
    reply = agent.turn(s, "لو سمحت، عايز أعرف أخبار القضية C-1004")
    assert reply.action == "identity_required"
    assert "الذكاء الاصطناعي" in reply.text and "مش إنسان" in reply.text and "حضرتك" in reply.text and not reply.case_data_shown
    code, case = agent.outbox[-1]["code"], agent.cases.get("C-1004")
    m, d, y = case["dob"].split("/")
    months = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر",
              "نوفمبر", "ديسمبر"]
    arabic_digits = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
    said = f"الكود {code.translate(arabic_digits)} وتاريخ ميلادي {int(d)} {months[int(m) - 1]} {y}"
    assert agent.turn(s, said).action == "identity_verified"
    reply = agent.turn(s, "القضية فيها إيه دلوقتي؟")
    assert reply.case_data_shown and "C-1004" in reply.text and "القضية" in reply.text
    reply = agent.turn(s, "عايز أحجز ميعاد المقابلة")
    assert reply.action == "offer_slots" and "الصبح" in reply.text
    assert not any(x in reply.text for x in (" AM", " PM", "Tue ", "Wed "))
    reply = agent.turn(s, "الأول")
    assert reply.action == "interview_booked" and "الصبح" in reply.text
    assert all(k[:3] in ("Mon", "Tue", "Wed", "Thu", "Fri") for k in agent.calendar)   # canonical record


def test_arabic_reply_mirrors_the_callers_words(tmp_path):
    agent = _agent(tmp_path, CaseDirectory({}))
    reply = agent.turn(agent.start(), "مفيش شغلانة والفلوس مش مكفية، أقدم إزاي؟").text
    assert "شغلانة" in reply and "فلوس" in reply and "7 CFR 273.2(i)" in reply


def test_arabic_handoff_and_crisis_line(tmp_path):
    agent = _agent(tmp_path)
    reply = agent.turn(agent.start(), "أنا مش عايز أعيش خلاص")
    assert reply.action == "handoff" and "988" in reply.text


def test_code_spoken_as_arabic_number_words():
    # Speech-to-text can write a code read aloud in Arabic as words, not digits.
    assert code_in("الكود سبعة واحد اتنين ستة تلاتة واحد") == "712631"
    assert code_in("الكود هو: صفر، تسعة، تمانية، أربعة، خمسة، ستة") == "098456"
    assert code_in("عندي تلاتة عيال وواحد في المدرسة") is None


@pytest.mark.parametrize("text,case", [
    ("عايز أعرف أخبار القضية بتاعتي سي ألف واربعة", "C-1004"),     # how a voice says 'C-1004' aloud
    ("القضية سي ألف وميتين وخمسة وعشرين", "C-1225"),
    ("القضية سي ١٠٠٤", "C-1004"),
    ("القضية C-1004", "C-1004"),
    ("عندي تلاتة عيال", None),
])
def test_case_numbers_said_in_arabic_words(text, case):
    from bcc.agent.service import case_ref
    assert case_ref(text) == case


def test_spoken_case_number_starts_the_identity_check(tmp_path):
    agent = _agent(tmp_path)
    reply = agent.turn(agent.start(), "مساء الخير لو سمحت عايز أعرف أخبار الأضياء بتاعتي سي ألف واربعة")
    assert reply.action == "identity_required" and agent.outbox


@pytest.mark.parametrize("n,lang,text", [
    (0, "ar", "مفيش مستندات"), (1, "ar", "مستند واحد"), (2, "ar", "مستندين"), (3, "ar", "3 مستندات"),
    (11, "ar", "11 مستند"), (1, "en", "1 document"), (3, "en", "3 documents"),
    (1, "es", "1 documento"), (2, "es", "2 documentos"),
])
def test_document_counts_agree_in_number(n, lang, text):
    from bcc.agent.service import doc_count
    assert doc_count(n, lang) == text


def test_money_sentence_agrees_with_every_money_word(tmp_path):
    from bcc.agent.dialect import CONCEPTS_AR
    from bcc.agent.service import say
    for word in CONCEPTS_AR["money_ar"]:
        style = detect_style(f"معيش {word} خالص، أقدم إزاي؟")
        text = say("apply", style)
        assert "قليلة" not in text and word in text, word     # 'القرشين قليلة' is ungrammatical


# Egyptian callers say the English program names inside Arabic sentences, and transcribers often
# write them in Latin letters. The agent must still hear the caller's word and reply with it in
# Arabic script. Sentences here are not from the voice holdout.
@pytest.mark.parametrize("text,word", [
    ("هو الـ SNAP بتاعي بيتجدد إمتى؟", "سناب"),
    ("عايزة أعرف الـ food stamps بتنزل كام في الشهر", "فود ستامبس"),
    ("كارت الـ Food Stamp بتاعي ضاع، أعمل إيه؟", "فود ستامب"),
    ("عايز أقدم على سناب", "سناب"),                   # Arabic script still wins
    ("عايز أقدم على كوبونات الأكل مش الـ snap", "كوبونات الأكل"),
])
def test_latin_program_names_inside_arabic_map_to_the_arabic_word(text, word):
    s = detect_style(text)
    assert s.lang == "ar" and s.term("program_ar") == word


def test_latin_loanword_match_is_whole_word_only():
    s = detect_style("بعتلك snapshot من الورق")
    assert s.term("program_ar") == "سناب (كوبونات الأكل)"   # the default, not the caller's word


def test_arabic_reply_mirrors_a_latin_written_program_name(tmp_path):
    agent = _agent(tmp_path, CaseDirectory({}))
    reply = agent.turn(agent.start(), "لو سمحت، إزاي أقدم على الـ Food Stamps؟").text
    assert "فود ستامبس" in reply and "Food Stamps" not in reply
