"""Case numbers, codes and language as speech-to-text writes them (found by eval/voice_stack_compare.py).

ElevenLabs voices read 'C-1007' as 'C dash 1007' ('C شرطة 1007' in Arabic), and Scribe writes
spoken digits as words. A real caller can say either, so the agent must read both.
"""
from bcc.agent.service import case_ref, code_in
from bcc.lang import detect_language


def test_case_numbers_said_with_dash_or_digit_words():
    for heard in ("When is my interview for C dash 1007?", "C-1007", "c 1007", "C. dash 1007",
                  "Status C one zero zero seven", "C dash one zero zero seven",
                  "mi caso C guion 1007", "mi caso C guión uno cero cero siete",
                  "رقم القضية C شرطة 1007", "للقضية السي شرطة 1007", "للقضية الـ C شرطة 1007",
                  "رقم القضية C. شرطة 1007."):
        assert case_ref(heard) == "C-1007", heard


def test_case_number_parsing_stays_strict():
    assert case_ref("I'm the applicant on C10008") is None        # five digits: misheard, ask again
    assert case_ref("I need one or two things") is None
    assert case_ref("the first one, please") is None


def test_codes_said_as_digit_words():
    assert code_in("Zero zero zero zero zero zero") == "000000"
    assert code_in("cero cero cero cero cero cero") == "000000"
    assert code_in("صفر صفر صفر صفر صفر صفر") == "000000"
    assert code_in("999,999 and December 31st, 1999.") == "999999"
    assert code_in("seven one two six three one, born July 15, 1986") == "712631"
    assert code_in("Zero zero zero zero zero") is None             # five digits is not a code
    assert code_in("I want option one") is None


def test_short_spanish_crisis_line_is_spanish():
    assert detect_language("Ya no quiero vivir") == "es"
    assert detect_language("Quiero hablar con alguien") == "es"
    assert detect_language("I want to talk to someone") == "en"
    assert detect_language("No, I don't") == "en"


def test_birth_dates_said_in_words():
    # As Scribe wrote them in the ElevenLabs demo recording (2026-12-07).
    from bcc.agent.service import dates_in
    assert dates_in("nací el seis de octubre de mil novecientos noventa y nueve") == ["1999-10-06"]
    assert dates_in("nací el seis de octubre de 1999") == ["1999-10-06"]
    assert dates_in("el quince de julio de mil novecientos ochenta y seis") == ["1986-07-15"]
    assert dates_in("el primero de enero de dos mil cinco") == ["2005-01-01"]
    assert dates_in("el veintitrés de mayo de dos mil") == ["2000-05-23"]
    assert dates_in("el treinta y uno de marzo de 1990") == ["1990-03-31"]
    assert dates_in("تاريخ ميلادي السادس من أكتوبر عام 1999") == ["1999-10-06"]
    assert dates_in("مواليد الخامس عشر من يوليو سنة 1986") == ["1986-07-15"]
    assert dates_in("الحادي والعشرين من مارس 1990") == ["1990-03-21"]
    assert dates_in("6 أكتوبر 1999") == ["1999-10-06"]


def test_code_and_worded_date_in_one_line():
    line = "El código es tres cero dos nueve cero siete y nací el seis de octubre de mil novecientos noventa y nueve"
    assert code_in(line) == "302907"
    assert code_in("الكود 167135 وتاريخ ميلادي السادس من أكتوبر عام 1999") == "167135"
    assert code_in("nací el seis de octubre de dos mil") is None
