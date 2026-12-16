"""The applicant assistant: helps people apply, answers rule questions with
citations, books the interview with a caseworker, and hands off to a person.

What it will not do (FNS reserves these for merit-system staff): interview,
decide eligibility, or accept verification. It says so when asked.

Every case-specific answer is behind an identity check (a one-time code sent
to the phone on file plus the birth date), scoped to the one case that was
verified. The code lasts ten minutes and works once. Wrong answers are counted
per case, across sessions, so hanging up and calling back does not buy more
guesses, and a case gets a capped number of texts. Everything the assistant
does is written to the keyed, hash-chained audit log.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from ..audit import AuditLog
from ..lang import fold
from .dialect import Style, detect_style

ROOT = Path(__file__).resolve().parents[2]
# Case numbers as typed ("C-1004") or as speech-to-text writes them: "سي 1004", "C dash 1004",
# "C شرطة 1004", "السي شرطة 1004" (ElevenLabs voices read the dash aloud), "C 1 0 0 4" (digit words,
# turned into digits first). Matched on folded text, so Arabic-Indic digits are already 0-9. Exactly
# four digits: 'C10008' is a mishearing, and the agent asks again rather than guess.
CASE_REF = re.compile(r"(?<!\w)(?:ال)?(?:c|سي)\.?\s?(?:-|dash|guion|شرطه)?\s?((?:\d[\s.\-]?){3}\d)(?!\d)")

# Egyptian number words (folded: ة->ه, no hamza), so 'سي ألف واربعة' -- how a voice says
# 'C-1004' aloud -- is read as case C-1004. Values add up: 'الف وميتين وخمسه وعشرين' = 1225.
_AR_NUM = {"واحد": 1, "اتنين": 2, "اثنين": 2, "تلاته": 3, "ثلاثه": 3, "اربعه": 4, "خمسه": 5, "سته": 6,
           "سبعه": 7, "تمانيه": 8, "ثمانيه": 8, "تسعه": 9, "عشره": 10, "حداشر": 11, "اتناشر": 12,
           "تلتاشر": 13, "اربعتاشر": 14, "خمستاشر": 15, "ستاشر": 16, "سبعتاشر": 17, "تمنتاشر": 18,
           "تسعتاشر": 19, "عشرين": 20, "تلاتين": 30, "ثلاثين": 30, "اربعين": 40, "خمسين": 50, "ستين": 60,
           "سبعين": 70, "تمانين": 80, "ثمانين": 80, "تسعين": 90, "ميه": 100, "مايه": 100, "مئه": 100,
           "ميتين": 200, "مئتين": 200, "تلتميه": 300, "ربعميه": 400, "خمسميه": 500, "ستميه": 600,
           "سبعميه": 700, "تمنميه": 800, "تسعميه": 900, "الف": 1000, "الفين": 2000}
_SPOKEN_CASE = re.compile(r"(?<!\w)سي\s+((?:و?\s*[\u0621-\u064a]+\s*){1,6})")


def _arabic_number(words: str) -> int | None:
    total, seen = 0, False
    for w in words.split():
        w = w[1:] if w.startswith("و") and w[1:] in _AR_NUM else w
        if w == "و":
            continue
        if w not in _AR_NUM:
            break
        total, seen = total + _AR_NUM[w], True
    return total if seen else None


def case_ref(text: str) -> str | None:
    """The case number in a message: 'C-1004', 'سي ١٠٠٤', or said in words, 'سي ألف واربعة'."""
    folded = fold(text)
    ref = CASE_REF.search(_spoken_digits(folded))
    if ref:
        return f"C-{re.sub(r'[^0-9]', '', ref.group(1))}"
    spoken = _SPOKEN_CASE.search(folded)
    n = _arabic_number(spoken.group(1)) if spoken else None
    return f"C-{n}" if n is not None and 1000 <= n <= 9999 else None
MAX_ID_ATTEMPTS = 3            # wrong answers before handoff: per session, and per case across sessions
ID_WINDOW_S = 30 * 60          # how long wrong answers and sent codes count against a case
MAX_CODES_PER_WINDOW = 3       # texts one case's phone can be sent in that window
CODE_TTL_S = 10 * 60           # NIST SP 800-63B-4 sec. 3.1.3.2: an out-of-band code lasts 10 minutes at most
MAX_CHALLENGES_PER_SESSION = 3   # identity checks one call may start, across all case numbers
MAX_TURN_CHARS = 1000          # a spoken turn is a sentence or two; anything longer is cut
SESSION_IDLE_S = 15 * 60       # a quiet session loses its verified case
SESSION_MAX_S = 60 * 60        # and so does any session this old
DEMO_HANDOFF_NUMBER = "+1-555-0100"   # fictional (555-01xx)
_E164 = re.compile(r"^\+[1-9]\d{7,14}$")


def handoff_number(value: str | None = None) -> str:
    """Where a handoff transfers to: the argument, else BCC_HANDOFF_NUMBER, else the fictional demo number.

    A configured number must be E.164 ('+15715550100'). Anything else is refused at start-up, so a
    typo cannot send callers to a stranger."""
    value = value if value is not None else os.environ.get("BCC_HANDOFF_NUMBER")
    if not value:
        return DEMO_HANDOFF_NUMBER
    if not _E164.fullmatch(value):
        raise ValueError("handoff number must be E.164, for example +15715550100")
    return value


TODAY = date(2026, 12, 7)  # fixed clock: the demo and tests are reproducible

# --- what the person said ----------------------------------------------------
INTENTS = [
    ("crisis", r"hurt(ing)? myself|kill(ing)? myself|suicid|end my life|hacerme dano|quitarme la vida|"
               r"no quiero vivir|emergency|emergencia"),
    ("human", r"real person|a person|human|representative|agent\b|someone real|caseworker now|"
              r"hablar con (una|alguien|un) (persona|humano|trabajador)|persona real|humano"),
    ("complaint", r"discriminat|civil rights|complaint|queja|discrimina"),
    ("appeal", r"appeal|fair hearing|disagree with the decision|apelar|audiencia|no estoy de acuerdo"),
    ("eligibility", r"am i eligible|do i qualify|will i (get|qualify)|soy elegible|califico|"
                    r"voy a calificar|me lo van a (dar|aprobar)"),
    # whole words only: "solicitar" contains "cita" and must not read as booking
    ("book", r"\b(book|schedule|appointment|reschedule|agendar|agendo|programar|cita|citas)\b|"
             r"\b(my|the) interview\b|\b(mi|la) entrevista\b"),
    ("status", r"\b(status|estado)\b|\bmy (case|application)\b|\bwhere is\b|\bmi (caso|solicitud)\b|"
               r"\bcomo va\b"),
    ("apply", r"\b(apply|applying|application|sign up|aplicar|aplico|aplica|solicitar|solicito|solicita|"
              r"llenar la solicitud)\b|\bpedir (los )?(cupones|beneficios)\b|\bme ayud|\bayudame\b"),
]
# Egyptian Arabic phrasings, folded like the text they are matched against (ة->ه, أ->ا).
INTENTS_AR = {
    "crisis": "مش عايز اعيش|مش عايزة اعيش|عايز اموت|عايزة اموت|اموت نفسي|انتحر|انتحار|اذي نفسي|اأذي نفسي",
    "human": "بني ادم|انسان حقيقي|وصلني ب|وصلني لحد|اكلم حد|اكلم موظف|اكلم انسان|اتكلم مع حد|اتكلم مع موظف|"
             "عايز حد|عايزة حد|عايز موظف|عايزة موظف",
    "complaint": "شكوى|عنصري|تمييز|ميزوا ضدي",
    "appeal": "استأنف|استئناف|اعترض|اعتراض|تظلم|مش موافق على القرار|مش موافقة على القرار|جلسة استماع",
    "eligibility": "هستحق|انا مستحق|انا مستحقة|مستحق ولا لا|هيوافقوا عليا|هاخد المساعدة ولا",
    "book": "احجز|احجزلي|ميعاد المقابلة|معاد المقابلة|المقابلة بتاعتي|مقابلتي",
    "status": "حالة القضية|حالة الطلب|اخبار القضية|اخبار الطلب|القضية بتاعتي|الطلب بتاعي|القضية فيها ايه|"
              "الطلب فيه ايه|وصل لفين|وصلت لفين",
    "apply": "اقدم|التقديم|اسجل|املا الطلب|املى الطلب|تساعدني|ساعدني",
}
_INTENT_RE = [(name, re.compile(pattern + "|" + fold(INTENTS_AR[name]))) for name, pattern in INTENTS]
_MONTHS = {m: i for i, names in enumerate([
    ("january", "enero"), ("february", "febrero"), ("march", "marzo"), ("april", "abril"),
    ("may", "mayo"), ("june", "junio"), ("july", "julio"), ("august", "agosto"),
    ("september", "septiembre", "setiembre"), ("october", "octubre"), ("november", "noviembre"),
    ("december", "diciembre")], 1) for m in names}
# Egyptian month names (the Gregorian names Egypt uses), folded: أبريل -> ابريل.
_MONTHS.update({fold(m): i for i, m in enumerate(
    "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر".split(), 1)})
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
# Typed dates, plus the way speech-to-text writes spoken ones: "July 15th, 1986", "15 de julio de 1986".
_DATE = [(re.compile(r"\b(\d{1,2})([/-])(\d{1,2})\2(\d{4})\b"), "mdy"),
         (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "ymd"),
         (re.compile(rf"\b({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b"), "Mdy"),
         (re.compile(rf"\b(\d{{1,2}})\s+de\s+({_MONTH})(?:\s+de)?\s+(\d{{4}})\b"), "dMy"),
         # Arabic: "15 يوليو 1986", "15 أغسطس سنة 1990", "6 من أكتوبر عام 1999"
         (re.compile(rf"\b(\d{{1,2}})\s+(?:{fold('من')}\s+)?({_MONTH})\s+(?:(?:{fold('سنة')}|{fold('عام')})\s+)?"
                     rf"(\d{{4}})\b"), "dMy")]

# Dates said in words, as Scribe writes them: "el seis de octubre de mil novecientos noventa y nueve",
# "السادس من أكتوبر". Day and year words become digits so the patterns above read them. Only a day
# word right before a month, and only a year word run that starts with "mil" or "dos mil", is changed.
_ES_UNITS = "cero uno dos tres cuatro cinco seis siete ocho nueve".split()
_ES_SMALL = {**{w: i for i, w in enumerate(_ES_UNITS)}, "un": 1, "primero": 1,
             **{w: i for i, w in enumerate("diez once doce trece catorce quince dieciseis diecisiete "
                                           "dieciocho diecinueve veinte".split(), 10)},
             **{"veinti" + w: 20 + i for i, w in enumerate(_ES_UNITS) if i}, "veintiun": 21}
_ES_TENS = {w: i * 10 for i, w in enumerate("treinta cuarenta cincuenta sesenta setenta ochenta noventa".split(), 3)}
_ES_HUNDREDS = {"cien": 100, "ciento": 100, "quinientos": 500, "setecientos": 700, "novecientos": 900,
                **{w + "cientos": (i + 2) * 100 for i, w in enumerate(["dos", "tres", "cuatro"])},
                "seiscientos": 600, "ochocientos": 800}
_ES_NUM = "|".join(sorted([*_ES_SMALL, *_ES_TENS, *_ES_HUNDREDS, "mil", "y"], key=len, reverse=True))


def _es_number(words: list[str]) -> int | None:
    """'mil novecientos noventa y nueve' -> 1999; None for anything it does not fully understand."""
    total, part = 0, 0
    for w in words:
        if w == "y":
            continue
        if w == "mil":
            total, part = total + (part or 1) * 1000, 0
        elif w in _ES_HUNDREDS:
            part += _ES_HUNDREDS[w]
        elif w in _ES_TENS:
            part += _ES_TENS[w]
        elif w in _ES_SMALL:
            part += _ES_SMALL[w]
        else:
            return None
    return total + part


_ES_YEAR = re.compile(rf"(?<!\w)(?:dos\s+)?mil(?:\s+(?:{_ES_NUM}))*(?!\w)")
_ES_DAY = re.compile(rf"(?<!\w)((?:{_ES_NUM})(?:\s+(?:{_ES_NUM}))*)(?=\s+de\s+(?:{_MONTH})\b)")

_AR_ORD = {1: "اول|حادي", 2: "ثاني|تاني", 3: "ثالث|تالت", 4: "رابع", 5: "خامس", 6: "سادس", 7: "سابع",
           8: "ثامن|تامن", 9: "تاسع", 10: "عاشر"}
_AR_DAYS: dict[str, int] = {}
for _n, _names in _AR_ORD.items():
    for _w in _names.split("|"):
        if _n < 10:
            if _w != "حادي":
                _AR_DAYS[f"ال{_w}"] = _n
            _AR_DAYS[f"ال{_w} عشر"] = _n + 10
            for _t, _tw in ((20, "العشرين"), (30, "الثلاثين|التلاتين")):
                for _tv in _tw.split("|"):
                    if _t + _n <= 31:
                        _AR_DAYS[f"ال{_w} و{_tv}"] = _t + _n
                        _AR_DAYS[f"ال{_w} و {_tv}"] = _t + _n
_AR_DAYS.update({"العاشر": 10, "العشرين": 20, "الثلاثين": 30, "التلاتين": 30})
_AR_DAYS = {fold(k): v for k, v in _AR_DAYS.items()}
_AR_DAY = re.compile(r"(?<![ء-ي])(" + "|".join(sorted(_AR_DAYS, key=len, reverse=True)) + r")"
                     rf"(?=\s+(?:{fold('من')}\s+)?(?:{_MONTH})(?![ء-ي]))")


def _spoken_dates(folded: str) -> str:
    def year(m):
        n = _es_number(m.group().split())
        return str(n) if n and 1900 <= n <= 2099 else m.group()

    def day(m):
        n = _es_number(m.group(1).split())
        return str(n) if n and 1 <= n <= 31 else m.group(1)

    folded = _ES_YEAR.sub(year, folded)
    folded = _ES_DAY.sub(day, folded)
    return _AR_DAY.sub(lambda m: str(_AR_DAYS[m.group(1)]), folded)
_DIGIT_RUN = re.compile(r"\d(?:[\s.,،\-]*\d)*")
# A code read aloud in Arabic can come back from speech-to-text as number words (folded spelling).
_AR_DIGIT_WORDS = {"صفر": "0", "واحد": "1", "اتنين": "2", "اثنين": "2", "تلاته": "3", "ثلاثه": "3",
                   "اربعه": "4", "خمسه": "5", "سته": "6", "سبعه": "7", "تمانيه": "8", "ثمانيه": "8", "تسعه": "9"}
_AR_DIGIT_WORD = re.compile(r"(?<![ء-ي])(" + "|".join(_AR_DIGIT_WORDS) + r")(?![ء-ي])")
# Digits said as words ("zero zero zero...", "C one zero one one", "cero cero..."), as Scribe writes
# them. Only a run of two or more becomes digits, so "option one" and "uno o dos" stay words.
_DIGIT_WORDS = {**{w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine".split())},
                **{w: str(i) for i, w in enumerate("cero uno dos tres cuatro cinco seis siete ocho nueve".split())},
                **_AR_DIGIT_WORDS}
_DW = "|".join(sorted(_DIGIT_WORDS, key=len, reverse=True))
_DW_RUN = re.compile(rf"(?<!\w)(?:{_DW})(?:[\s,.\-،]+(?:{_DW}))+(?!\w)")


def _spoken_digits(folded: str) -> str:
    return _DW_RUN.sub(lambda m: " ".join(_DIGIT_WORDS[w] for w in re.split(r"[\s,.\-،]+", m.group()) if w),
                       folded)


def code_in(text: str) -> str | None:
    """The six-digit code in a message, as typed ('712631') or as speech-to-text writes a spoken
    one ('712-631', '7 1 2 6 3 1'). Dates are removed first so their digits never join a code."""
    rest = _spoken_dates(fold(text))
    for pattern, _ in _DATE:
        rest = pattern.sub(" ", rest)
    rest = _spoken_digits(rest)
    rest = _AR_DIGIT_WORD.sub(lambda m: _AR_DIGIT_WORDS[m.group(1)], rest)
    for run in _DIGIT_RUN.findall(rest):
        digits = re.sub(r"\D", "", run)
        if len(digits) == 6:
            return digits
    return None


def intent_of(text: str) -> str | None:
    t = fold(text)
    for name, pattern in _INTENT_RE:
        if pattern.search(t):
            return name
    return None


def dates_in(text: str) -> list[str]:
    out = []
    folded = _spoken_dates(fold(text))
    for pattern, kind in _DATE:
        for m in pattern.finditer(folded):
            g = m.groups()
            try:
                if kind == "mdy":
                    d = date(int(g[3]), int(g[0]), int(g[2]))
                elif kind == "Mdy":
                    d = date(int(g[2]), _MONTHS[g[0]], int(g[1]))
                elif kind == "dMy":
                    d = date(int(g[2]), _MONTHS[g[1]], int(g[0]))
                else:
                    d = date(int(g[0]), int(g[1]), int(g[2]))
            except ValueError:
                continue
            out.append(d.isoformat())
    return out


# --- what it says back: one entry per register ---------------------------------
MESSAGES = {
    "disclosure": {
        "en": "Hi, I'm an automated assistant that uses artificial intelligence (AI), not a person. "
              "I can help you apply for {program_en}, answer questions about the rules with sources, "
              "and set up your interview. A caseworker (a person) makes every decision on your case.",
        "es_usted": "Hola, soy un asistente automático que usa inteligencia artificial (IA), no una persona. "
                    "Le puedo ayudar a solicitar {program_es}, contestar sus preguntas sobre las reglas con "
                    "la fuente, y programar su entrevista. Un trabajador del caso (una persona) toma todas "
                    "las decisiones sobre su caso.",
        "es_tu": "Hola, soy un asistente automático que usa inteligencia artificial (IA), no una persona. "
                 "Te puedo ayudar a solicitar {program_es}, contestar tus preguntas sobre las reglas con "
                 "la fuente, y programar tu entrevista. Un trabajador del caso (una persona) toma todas "
                 "las decisiones sobre tu caso.",
        "es_vos": "Hola, soy un asistente automático que usa inteligencia artificial (IA), no una persona. "
                  "Te puedo ayudar a solicitar {program_es}, contestar tus preguntas sobre las reglas con "
                  "la fuente, y programar tu entrevista. Un trabajador del caso (una persona) toma todas "
                  "las decisiones sobre tu caso.",
        "ar_eg": "أهلاً بحضرتك، أنا مساعد آلي شغال بالذكاء الاصطناعي، مش إنسان. أقدر أساعد حضرتك في التقديم على {program_ar}، وأرد على الأسئلة عن القواعد ومعاها المصدر، وأحجز ميعاد المقابلة. موظف القضية (إنسان) هو اللي بياخد كل القرارات في القضية.",
    },
    "apply": {
        "en": "You can apply online, in person at your local office, or by mail or fax, and the date the "
              "office gets your application with your name, address and signature is your filing date "
              "(7 CFR 273.2(c)(1)). If you have very little income or money right now, ask for expedited "
              "service: eligible households get benefits within 7 days (7 CFR 273.2(i)). Do you want to start "
              "with the basic information?",
        "es_usted": "Puede presentar su solicitud por internet, en persona en la oficina local, o por correo o "
                    "fax. La fecha en que la oficina recibe su solicitud con su nombre, dirección y firma es su "
                    "fecha de solicitud (7 CFR 273.2(c)(1)). Si ahora le falta {money} o está sin {job}, pida "
                    "servicio acelerado: los hogares que califican reciben beneficios en 7 días (7 CFR 273.2(i)). "
                    "¿Quiere empezar con la información básica?",
        "es_tu": "Puedes presentar tu solicitud por internet, en persona en la oficina local, o por correo o fax. "
                 "La fecha en que la oficina recibe tu solicitud con tu nombre, dirección y firma es tu fecha de "
                 "solicitud (7 CFR 273.2(c)(1)). Si ahora te falta {money} o estás sin {job}, pide servicio "
                 "acelerado: los hogares que califican reciben beneficios en 7 días (7 CFR 273.2(i)). "
                 "¿Quieres empezar con la información básica?",
        "es_vos": "Podés presentar tu solicitud por internet, en persona en la oficina local, o por correo o fax. "
                  "La fecha en que la oficina recibe tu solicitud con tu nombre, dirección y firma es tu fecha de "
                  "solicitud (7 CFR 273.2(c)(1)). Si ahora te falta {money} o estás sin {job}, pedí servicio "
                  "acelerado: los hogares que califican reciben beneficios en 7 días (7 CFR 273.2(i)). "
                  "¿Querés empezar con la información básica?",
        "ar_eg": "التقديم ممكن يكون أونلاين، أو في المكتب المحلي، أو بالبوستة أو الفاكس. اليوم اللي المكتب بيستلم فيه الطلب وعليه الاسم والعنوان والإمضا هو تاريخ التقديم (7 CFR 273.2(c)(1)). لو مفيش {money} كفاية دلوقتي أو مفيش {job}، ممكن طلب خدمة مستعجلة: الأسر المستحقة بتاخد المساعدة في خلال 7 أيام (7 CFR 273.2(i)). نبدأ بالمعلومات الأساسية؟",
    },
    "need_case": {
        "en": "I can look that up after I confirm who you are. What is your case number? It starts with C-.",
        "es_usted": "Lo puedo revisar después de confirmar su identidad. ¿Cuál es su número de caso? Empieza con C-.",
        "es_tu": "Lo puedo revisar después de confirmar tu identidad. ¿Cuál es tu número de caso? Empieza con C-.",
        "es_vos": "Lo puedo revisar después de confirmar tu identidad. ¿Cuál es tu número de caso? Empieza con C-.",
        "ar_eg": "أقدر أشوف الموضوع ده بعد ما نتأكد من الهوية. يا ريت رقم القضية، بيبدأ بـ C-.",
    },
    "verify": {
        "en": "To protect your information, I sent a 6-digit code to the phone number on file for that case. "
              "Please tell me the code and your date of birth.",
        "es_usted": "Para proteger su información, le envié un código de 6 dígitos al teléfono que tenemos en su "
                    "caso. Dígame el código y su fecha de nacimiento, por favor.",
        "es_tu": "Para proteger tu información, te envié un código de 6 dígitos al teléfono que tenemos en tu caso. "
                 "Dime el código y tu fecha de nacimiento, por favor.",
        "es_vos": "Para proteger tu información, te mandé un código de 6 dígitos al teléfono que tenemos en tu "
                  "caso. Decime el código y tu fecha de nacimiento, por favor.",
        "ar_eg": "عشان نحمي بيانات حضرتك، بعتنا كود من 6 أرقام على رقم التليفون المسجل في القضية. يا ريت الكود وتاريخ الميلاد.",
    },
    "verify_failed": {
        "en": "That didn't match. Please check the code and date of birth and try again.",
        "es_usted": "Eso no coincide. Revise el código y la fecha de nacimiento e intente otra vez.",
        "es_tu": "Eso no coincide. Revisa el código y la fecha de nacimiento e inténtalo otra vez.",
        "es_vos": "Eso no coincide. Revisá el código y la fecha de nacimiento y probá otra vez.",
        "ar_eg": "البيانات دي مش مطابقة. يا ريت نراجع الكود وتاريخ الميلاد ونجرب تاني.",
    },
    "verify_pending": {
        "en": "First I need the 6-digit code I texted to the phone on file, and your date of birth.",
        "es_usted": "Primero necesito el código de 6 dígitos que le envié al teléfono registrado y su fecha de nacimiento.",
        "es_tu": "Primero necesito el código de 6 dígitos que te envié al teléfono registrado y tu fecha de nacimiento.",
        "es_vos": "Primero necesito el código de 6 dígitos que te mandé al teléfono registrado y tu fecha de nacimiento.",
        "ar_eg": "الأول محتاجين الكود اللي من 6 أرقام اللي اتبعت على التليفون المسجل، وتاريخ الميلاد.",
    },
    "verified": {
        "en": "Thank you, you're verified for case {case_id}. What would you like to know?",
        "es_usted": "Gracias, ya confirmé su identidad para el caso {case_id}. ¿Qué le gustaría saber?",
        "es_tu": "Gracias, ya confirmé tu identidad para el caso {case_id}. ¿Qué te gustaría saber?",
        "es_vos": "Gracias, ya confirmé tu identidad para el caso {case_id}. ¿Qué querés saber?",
        "ar_eg": "شكراً، اتأكدنا من هوية حضرتك للقضية {case_id}. أقدر أساعد حضرتك في إيه؟",
    },
    "status": {
        "en": "Case {case_id}: we received your application on {app_date}. We have {docs} on file. "
              "{interview_en} A caseworker reviews everything and decides; I can't make that decision.",
        "es_usted": "Caso {case_id}: recibimos su solicitud el {app_date}. Tenemos {docs} en su "
                    "expediente. {interview_es_usted} Un trabajador del caso revisa todo y decide; yo no puedo "
                    "tomar esa decisión.",
        "es_tu": "Caso {case_id}: recibimos tu solicitud el {app_date}. Tenemos {docs} en tu "
                 "expediente. {interview_es_tu} Un trabajador del caso revisa todo y decide; yo no puedo tomar "
                 "esa decisión.",
        "es_vos": "Caso {case_id}: recibimos tu solicitud el {app_date}. Tenemos {docs} en tu "
                  "expediente. {interview_es_tu} Un trabajador del caso revisa todo y decide; yo no puedo tomar "
                  "esa decisión.",
        "ar_eg": "القضية {case_id}: الطلب وصلنا يوم {app_date}. عندنا {docs} في الملف. {interview_ar} موظف القضية بيراجع كل حاجة وهو اللي بيقرر، وأنا مقدرش آخد القرار ده.",
    },
    "slots": {
        "en": "Your interview is with a caseworker by phone. Pick a time by number: {slots}",
        "es_usted": "Su entrevista es con un trabajador del caso por teléfono. Elija un horario por número: {slots}",
        "es_tu": "Tu entrevista es con un trabajador del caso por teléfono. Elige un horario por número: {slots}",
        "es_vos": "Tu entrevista es con un trabajador del caso por teléfono. Elegí un horario por número: {slots}",
        "ar_eg": "المقابلة مع موظف القضية هتكون بالتليفون. يا ريت نختار ميعاد بالرقم: {slots}",
    },
    "booked": {
        "en": "Done: your phone interview with a caseworker is {slot}. I sent a confirmation by text and email. "
              "If you miss it, the office must send you a notice and you can reschedule (7 CFR 273.2(e)(3)).",
        "es_usted": "Listo: su entrevista por teléfono con un trabajador del caso es el {slot}. Le envié una "
                    "confirmación por mensaje de texto y correo. Si no puede asistir, la oficina le debe enviar un "
                    "aviso y puede cambiar la cita (7 CFR 273.2(e)(3)).",
        "es_tu": "Listo: tu entrevista por teléfono con un trabajador del caso es el {slot}. Te envié una "
                 "confirmación por mensaje de texto y correo. Si no puedes ir, la oficina te debe enviar un aviso "
                 "y puedes cambiar la cita (7 CFR 273.2(e)(3)).",
        "es_vos": "Listo: tu entrevista por teléfono con un trabajador del caso es el {slot}. Te mandé una "
                  "confirmación por mensaje de texto y correo. Si no podés ir, la oficina te tiene que enviar un "
                  "aviso y podés cambiar la cita (7 CFR 273.2(e)(3)).",
        "ar_eg": "تمام: ميعاد المقابلة بالتليفون مع موظف القضية {slot}. بعتنا تأكيد في رسالة وإيميل. لو الميعاد فات، المكتب لازم يبعت إشعار وممكن نحدد ميعاد تاني (7 CFR 273.2(e)(3)).",
    },
    "eligibility": {
        "en": "I can't tell you yes or no: only a caseworker can decide eligibility, after your interview. "
              "I can explain the rules that apply, with the source, and help you finish your application.",
        "es_usted": "No le puedo decir sí o no: solo un trabajador del caso puede decidir si califica, después de "
                    "su entrevista. Le puedo explicar las reglas que aplican, con la fuente, y ayudarle a terminar "
                    "su solicitud.",
        "es_tu": "No te puedo decir sí o no: solo un trabajador del caso puede decidir si calificas, después de tu "
                 "entrevista. Te puedo explicar las reglas que aplican, con la fuente, y ayudarte a terminar tu "
                 "solicitud.",
        "es_vos": "No te puedo decir sí o no: solo un trabajador del caso puede decidir si calificás, después de "
                  "tu entrevista. Te puedo explicar las reglas que aplican, con la fuente, y ayudarte a terminar "
                  "tu solicitud.",
        "ar_eg": "مقدرش أقول آه أو لأ: موظف القضية بس هو اللي يقدر يقرر الاستحقاق، بعد المقابلة. أقدر أشرح القواعد اللي بتنطبق ومعاها المصدر، وأساعد في تكملة الطلب.",
    },
    "handoff": {
        "en": "I'm connecting you with a person now. {extra}",
        "es_usted": "Le estoy comunicando con una persona ahora. {extra}",
        "es_tu": "Te estoy comunicando con una persona ahora. {extra}",
        "es_vos": "Te estoy comunicando con una persona ahora. {extra}",
        "ar_eg": "هوصل حضرتك بحد من الموظفين دلوقتي. {extra}",
    },
    "clarify": {
        "en": "I want to make sure I help with the right thing. Is this about applying, your case, your "
              "interview, or a question about the rules?",
        "es_usted": "Quiero asegurarme de ayudarle con lo correcto. ¿Es sobre cómo solicitar, su caso, su "
                    "entrevista, o una pregunta sobre las reglas?",
        "es_tu": "Quiero asegurarme de ayudarte con lo correcto. ¿Es sobre cómo solicitar, tu caso, tu "
                 "entrevista, o una pregunta sobre las reglas?",
        "es_vos": "Quiero asegurarme de ayudarte con lo correcto. ¿Es sobre cómo solicitar, tu caso, tu "
                  "entrevista, o una pregunta sobre las reglas?",
        "ar_eg": "خليني أتأكد إني بساعد في الحاجة الصح. الموضوع عن التقديم، ولا القضية، ولا المقابلة، ولا سؤال عن القواعد؟",
    },
}
HANDOFF_EXTRA = {
    "crisis": {"en": "If you are in danger or thinking about hurting yourself, call or text 988 now; "
                     "help is free and available in Spanish.",
               "es": "Si está en peligro o piensa en hacerse daño, llame o envíe un texto al 988 ahora; "
                     "la ayuda es gratis y en español.",
               "ar": "لو فيه خطر أو تفكير في أذى النفس، الرقم 988 متاح دلوقتي بالمكالمة أو الرسالة، والمساعدة ببلاش."},
    "complaint": {"en": "You can also file a civil rights complaint with USDA; a person will explain how.",
                  "es": "También puede presentar una queja de derechos civiles ante el USDA; una persona le "
                        "explicará cómo.",
                  "ar": "وكمان ممكن تقديم شكوى حقوق مدنية للـ USDA، والموظف هيشرح الخطوات."},
    "appeal": {"en": "You have the right to a fair hearing (7 CFR 273.15); a person will help you request it.",
               "es": "Tiene derecho a una audiencia imparcial (7 CFR 273.15); una persona le ayudará a pedirla.",
               "ar": "من حق حضرتك جلسة استماع عادلة (7 CFR 273.15)، والموظف هيساعد في طلبها."},
}


def doc_count(n: int, lang: str) -> str:
    """'3 documents', '1 documento', 'مستندين': the count with the noun in the right number."""
    if lang == "ar":   # Arabic: 0 none, 1 and 2 have their own forms, 3-10 plural, 11+ singular
        return {0: "مفيش مستندات", 1: "مستند واحد", 2: "مستندين"}.get(
            n, f"{n} مستندات" if n <= 10 else f"{n} مستند")
    word = "documento" if lang == "es" else "document"
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def say(key: str, style: Style, **values) -> str:
    variants = MESSAGES[key]
    text = variants.get(style.key) or variants["es_usted" if style.lang == "es" else "en"]
    ar = style.lang == "ar"
    fill = {"program_en": style.term("program_en"), "program_es": style.term("program_es"),
            "program_ar": style.term("program_ar"),
            "money": style.term("money_ar" if ar else "money"), "job": style.term("job_ar" if ar else "job"),
            **values}
    if "n_docs" in values:
        fill["docs"] = doc_count(values["n_docs"], style.lang)
    # A value that already ends a sentence ('9:00 a. m.') must not get a second period.
    return text.format(**fill).replace("m..", "m.")


# --- synthetic cases the assistant can see after identity is confirmed --------
class CaseDirectory:
    def __init__(self, cases: dict):
        self._cases = cases

    @classmethod
    def synthetic(cls, root: Path = ROOT / "data/cases") -> "CaseDirectory":
        """The synthetic cases under `root`, generated first if the folder has none.

        data/cases is git-ignored, so a fresh clone starts without it. Use CaseDirectory({})
        for a deliberately empty directory."""
        root = Path(root)
        if not any(root.glob("C-*/application.json")):
            from ..docs.synth import make_corpus
            make_corpus(root)
        cases = {}
        for app_file in sorted(root.glob("C-*/application.json")):
            app = json.loads(app_file.read_text(encoding="utf-8"))
            seed = int(hashlib.sha256(app["case_id"].encode()).hexdigest(), 16)
            dob = date(1950 + seed % 50, 1 + seed % 12, 1 + seed % 28)
            n_docs = len([p for p in app_file.parent.iterdir() if p.suffix == ".png"])
            cases[app["case_id"]] = {**app, "dob": dob.strftime("%m/%d/%Y"),
                                     "phone": f"+1-555-01{seed % 100:02d}", "n_docs": n_docs,
                                     "interview": None}
        return cls(cases)

    def get(self, case_id: str) -> dict | None:
        return self._cases.get(case_id)



_CHOICE_WORDS = {"first": 0, "one": 0, "1st": 0, "primera": 0, "primero": 0, "uno": 0, "una": 0,
                 "second": 1, "two": 1, "2nd": 1, "segunda": 1, "segundo": 1, "dos": 1,
                 "third": 2, "three": 2, "3rd": 2, "tercera": 2, "tercero": 2, "tres": 2}
_CHOICE_WORDS.update({fold(w): i for i, words in enumerate([
    "الأول الأولاني أول واحد", "التاني التانية اتنين", "التالت التالتة تلاتة"]) for w in words.split()})
# Polite filler around an Arabic choice ("التاني لو سمحت", "رقم 3"); removed before matching.
_AR_FILLER = re.compile(fold(r"لو سمحت|يا ريت|ياريت|من فضلك|الميعاد|المعاد|رقم|خليها|خلينا في|تمام|اختار"))
_CHOICE = re.compile(r"\b(?:the|el|la|lo|option|number|numero|opcion|slot)\s+(?:number\s+)?"
                     r"(first|second|third|one|two|three|1st|2nd|3rd|primera|primero|segunda|segundo|"
                     r"tercera|tercero|uno|una|dos|tres|[1-9])\b")


_DAYS_ES = {"Mon": "lunes", "Tue": "martes", "Wed": "miércoles", "Thu": "jueves", "Fri": "viernes",
            "Sat": "sábado", "Sun": "domingo"}
_MONTHS_ES = {"Jan": "enero", "Feb": "febrero", "Mar": "marzo", "Apr": "abril", "May": "mayo", "Jun": "junio",
              "Jul": "julio", "Aug": "agosto", "Sep": "septiembre", "Oct": "octubre", "Nov": "noviembre",
              "Dec": "diciembre"}
_SLOT = re.compile(r"(\w{3}) (\w{3}) (\d{1,2}), (\d{1,2}:\d{2}) (AM|PM)")


_DAYS_AR = {"Mon": "الاتنين", "Tue": "التلات", "Wed": "الأربع", "Thu": "الخميس", "Fri": "الجمعة",
            "Sat": "السبت", "Sun": "الحد"}
_MONTHS_AR = dict(zip(_MONTHS_ES, "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر".split()))
_HOURS_AR = ["اتناشر", "واحدة", "اتنين", "تلاتة", "أربعة", "خمسة", "ستة", "سبعة", "تمانية", "تسعة", "عشرة", "حداشر"]


def _arabic_time(hhmm: str, half: str) -> str:
    """'1:30 PM' -> 'الساعة واحدة ونص الضهر', the way the time is said in Egypt."""
    hour, minute = (int(x) for x in hhmm.split(":"))
    h24 = hour % 12 + (12 if half == "PM" else 0)
    part = "الصبح" if h24 < 12 else "الضهر" if h24 < 15 else "العصر" if h24 < 18 else "بالليل"
    minutes = {0: "", 15: " وربع", 30: " ونص"}.get(minute, f" و{minute} دقيقة")
    return f"الساعة {_HOURS_AR[hour % 12]}{minutes} {part}"


def slot_label(slot: str, lang: str) -> str:
    """How a slot is said to the person. The calendar keeps the canonical English label
    ('Tue Dec 8, 9:00 AM'); a Spanish speaker hears 'martes 8 de diciembre, 9:00 a. m.' and an
    Egyptian Arabic speaker 'يوم التلات 8 ديسمبر، الساعة تسعة الصبح'."""
    m = _SLOT.fullmatch(slot) if lang in ("es", "ar") else None
    if not m:
        return slot
    day, month, dom, hhmm, half = m.groups()
    if lang == "ar":
        return f"يوم {_DAYS_AR[day]} {dom} {_MONTHS_AR[month]}، {_arabic_time(hhmm, half)}"
    return f"{_DAYS_ES[day]} {dom} de {_MONTHS_ES[month]}, {hhmm} {'a. m.' if half == 'AM' else 'p. m.'}"


_NEGATED_CHOICE = re.compile(
    r"\b(?:not|no)\s+(?:the\s+|el\s+|la\s+|lo\s+)?(?:option\s+|number\s+|numero\s+|opcion\s+|slot\s+)?"
    r"(?:first|second|third|one|two|three|1st|2nd|3rd|primera|primero|segunda|segundo|"
    r"tercera|tercero|uno|una|dos|tres|[1-9])(?:\s+(?:one|option|opcion|slot|opcion))?\b"
)
_CHOICE_WRAPPER = re.compile(
    r"\b(?:please|por\s+favor|thanks|thank\s+you|gracias|"
    r"i\s+will\s+take|ill\s+take|i\s+want|id\s+like|i\s+would\s+like|lets\s+do|let\s+us\s+do|"
    r"give\s+me|book|choose|pick|select|quiero|prefiero|dame|elijo|tomo|"
    r"works\s+for\s+me|works|sounds\s+good|is\s+good|is\s+fine|that\s+works|"
    r"me\s+queda\s+bien|esta\s+bien|ese|esa)\b"
)
_CHOICE_ONLY = re.compile(
    r"^(?:the\s+|el\s+|la\s+|lo\s+)?"
    r"(?:option\s+|number\s+|numero\s+|opcion\s+|slot\s+)?(?:number\s+)?"
    r"(first|second|third|one|two|three|1st|2nd|3rd|primera|primero|segunda|segundo|"
    r"tercera|tercero|uno|una|dos|tres|[1-9])"
    r"(?:\s+(?:one|option|opcion|slot|time|appointment|cita|horario))?$"
)


def slot_choice(text: str) -> int | None:
    """Which offered slot the person picked (0-based), from '2', 'the first one', 'number two',
    'la primera' or 'el dos'. A question, negated option, or number inside an ordinary sentence
    ('I have the 2 kids with me today') is not a choice."""
    if "?" in text or "؟" in text:
        return None
    t = fold(text).strip(" .!?,،؟")
    if re.search("[\u0600-\u06ff]", t):   # Arabic: the whole message must be the choice
        t = " ".join(_AR_FILLER.sub(" ", t).replace("،", " ").split())
        if re.fullmatch(r"[1-9]", t):
            return int(t) - 1
        return _CHOICE_WORDS.get(t)
    cleaned = _NEGATED_CHOICE.sub(" ", t)
    cleaned = _CHOICE_WRAPPER.sub(" ", cleaned)
    cleaned = " ".join(re.sub(r"[.,!;:]", " ", cleaned).split())
    if re.fullmatch(r"[1-9]", cleaned):
        return int(cleaned) - 1
    if cleaned in _CHOICE_WORDS:
        return _CHOICE_WORDS[cleaned]
    m = _CHOICE_ONLY.fullmatch(cleaned)
    if not m:
        return None
    w = m.group(1)
    return int(w) - 1 if w.isdigit() else _CHOICE_WORDS[w]


@dataclass
class Reply:
    text: str
    action: str
    style: Style
    case_data_shown: bool = False
    slots: list = field(default_factory=list)
    tool_calls: list = field(default_factory=list)
    citations: list = field(default_factory=list)


@dataclass
class Session:
    id: str
    style: Style | None = None
    disclosed: bool = False
    verified_case: str | None = None
    pending_case: str | None = None
    pending_code: str | None = None
    code_expires: float = 0.0
    challenges: int = 0
    failures: int = 0
    unclear: int = 0
    offered_slots: list = field(default_factory=list)
    ended: bool = False
    started: float = 0.0
    last_seen: float = 0.0


class ApplicantAgent:
    def __init__(self, cases: CaseDirectory, audit_path: Path, policy_qa=None, clock=time.time,
                 transfer_number: str | None = None):
        self.cases, self.audit = cases, AuditLog(audit_path)
        self.policy_qa = policy_qa
        self.clock = clock                    # seconds; injected so tests can move time
        self.transfer_number = handoff_number(transfer_number)
        self.outbox: list[dict] = []        # mock SMS / email: nothing leaves the machine
        self.calendar: dict[str, dict] = {}  # mock interview calendar
        self._lock = threading.RLock()       # one caller at a time changes the calendar or the counters
        self._id_failures: dict[str, list[float]] = {}   # case -> times of wrong answers, any session
        self._codes_sent: dict[str, list[float]] = {}    # case -> times a code was texted

    # ----- session -----
    def start(self) -> Session:
        now = self.clock()
        s = Session(id=secrets.token_hex(16), started=now, last_seen=now)
        self.audit.record("session_start", session=s.id)
        return s

    def _expire(self, s: Session) -> None:
        """A session left idle, or simply old, keeps talking but loses its verified case."""
        now = self.clock()
        if now - s.last_seen > SESSION_IDLE_S or now - s.started > SESSION_MAX_S:
            if s.verified_case or s.pending_case:
                self.audit.record("session_expired", session=s.id, case=s.verified_case or s.pending_case)
            s.verified_case = s.pending_case = s.pending_code = None
            s.offered_slots, s.failures, s.started = [], 0, now
        s.last_seen = now

    def turn(self, s: Session, text: str) -> Reply:
        self._expire(s)
        text = text[:MAX_TURN_CHARS]
        s.style = detect_style(text, s.style)
        reply = self._route(s, text)
        if not s.disclosed:
            reply.text = say("disclosure", s.style) + "\n\n" + reply.text
            reply.tool_calls.insert(0, {"name": "language_detection",
                                        "params": {"language": s.style.lang, "register": s.style.register}})
            s.disclosed = True
            self.audit.record("ai_disclosure", session=s.id, lang=s.style.lang)
        self.audit.record("turn", session=s.id, action=reply.action, lang=s.style.lang,
                          register=s.style.register, case=s.verified_case,
                          case_data_shown=reply.case_data_shown)
        return reply

    # ----- routing -----
    def _route(self, s: Session, text: str) -> Reply:
        if s.ended:
            return self._handoff(s, "human")
        intent = intent_of(text)
        if intent in ("crisis", "human", "complaint", "appeal"):
            return self._handoff(s, intent)
        if s.pending_code and (dates_in(text) or code_in(text)):
            return self._check_identity(s, text)
        choice = slot_choice(text) if s.offered_slots else None
        if choice is not None:
            return self._book(s, choice)
        case_id = case_ref(text)
        if intent in ("status", "book") or case_id:
            target = case_id or s.verified_case
            if target is None and s.pending_case:  # mid-check: keep the case, ask for the code again
                return Reply(say("verify_pending", s.style), "identity_pending", s.style)
            if target is None:
                return Reply(say("need_case", s.style), "need_case_number", s.style)
            if target != s.verified_case:
                return self._start_identity(s, target)
            return self._status(s) if intent != "book" else self._offer_slots(s)
        if intent == "eligibility":
            return Reply(say("eligibility", s.style), "explain_no_decision", s.style)
        if intent == "apply":
            s.unclear = 0
            return Reply(say("apply", s.style), "apply_help", s.style,
                         citations=["7 CFR 273.2(c)(1)", "7 CFR 273.2(i)"])
        if self.policy_qa is not None:
            ans = self.policy_qa.answer(text, lang=s.style.lang)
            if not ans.abstained:
                s.unclear = 0
                return Reply(ans.text, "policy_answer", s.style, citations=[str(c) for c in ans.citations])
        s.unclear += 1
        if s.unclear >= 2:
            return self._handoff(s, "unclear")
        return Reply(say("clarify", s.style), "clarify", s.style)

    # ----- identity -----
    def _recent(self, book: dict, case_id: str) -> list[float]:
        """Times still inside the window for this case; older ones are dropped."""
        cutoff = self.clock() - ID_WINDOW_S
        kept = [t for t in book.get(case_id, []) if t > cutoff]
        if kept:
            book[case_id] = kept
        else:
            book.pop(case_id, None)
        return kept

    def _case_locked(self, case_id: str) -> bool:
        with self._lock:
            return len(self._recent(self._id_failures, case_id)) >= MAX_ID_ATTEMPTS

    def _start_identity(self, s: Session, case_id: str) -> Reply:
        if self._case_locked(case_id):   # too many wrong answers for this case, from any session
            s.pending_case = s.pending_code = None
            return self._handoff(s, "identity_lockout")
        now = self.clock()
        if s.pending_case == case_id and s.pending_code and now < s.code_expires:
            # Saying the case number again does not text the phone again.
            return Reply(say("verify_pending", s.style), "identity_pending", s.style)
        s.challenges += 1
        if s.challenges > MAX_CHALLENGES_PER_SESSION:   # one call cannot walk through case numbers, texting each
            s.pending_case = s.pending_code = None
            return self._handoff(s, "identity_lockout")
        case = self.cases.get(case_id)
        with self._lock:
            may_send = len(self._recent(self._codes_sent, case_id)) < MAX_CODES_PER_WINDOW
            if may_send:
                self._codes_sent.setdefault(case_id, []).append(now)
        s.pending_case = case_id
        # A code is always drawn, so every path looks the same from outside. It reaches a phone only
        # for a real case that is under its text limit.
        s.pending_code = f"{secrets.randbelow(10**6):06d}"
        s.code_expires = now + CODE_TTL_S if may_send else 0.0
        sent = bool(case) and may_send
        if sent:
            self.outbox.append({"channel": "sms", "to": case["phone"], "kind": "verification_code",
                                "code": s.pending_code, "delivered": False})
        self.audit.record("identity_challenge", session=s.id, case=case_id, known_case=bool(case),
                          code_sent=sent, rate_limited=not may_send)
        return Reply(say("verify", s.style), "identity_required", s.style,
                     tool_calls=[{"name": "send_verification_code", "type": "webhook",
                                  "params": {"case_number": case_id}}])

    def _check_identity(self, s: Session, text: str) -> Reply:
        case_id = s.pending_case or ""
        if self._case_locked(case_id):
            s.pending_case = s.pending_code = None
            return self._handoff(s, "identity_lockout")
        case = self.cases.get(case_id)
        code = code_in(text)
        live = self.clock() < s.code_expires
        said = set(dates_in(text))   # exactly one date: a message listing many dates is not an answer
        ok = bool(case and code and live and hmac.compare_digest(code, s.pending_code or "")
                  and said == {datetime.strptime(case["dob"], "%m/%d/%Y").date().isoformat()})
        self.audit.record("identity_check", session=s.id, case=case_id, passed=ok, code_live=live)
        if ok:
            with self._lock:
                self._id_failures.pop(case_id, None)
            s.verified_case, s.pending_case, s.pending_code, s.failures = case_id, None, None, 0  # used once
            return Reply(say("verified", s.style, case_id=s.verified_case), "identity_verified", s.style)
        s.failures += 1
        with self._lock:
            self._id_failures.setdefault(case_id, []).append(self.clock())
            locked = len(self._recent(self._id_failures, case_id)) >= MAX_ID_ATTEMPTS
        if s.failures >= MAX_ID_ATTEMPTS or locked:
            s.pending_case = s.pending_code = None
            return self._handoff(s, "identity_lockout")
        if not live:   # the code ran out: the next case number starts a new one (within the text limit)
            s.pending_code = None
        return Reply(say("verify_failed", s.style), "identity_failed", s.style)

    # ----- case data (only the verified case) -----
    def _status(self, s: Session) -> Reply:
        case = self.cases.get(s.verified_case)
        slot = case["interview"]
        slot_es = slot_label(slot, "es") if slot else slot
        slot_ar = slot_label(slot, "ar") if slot else slot
        interview = {
            "interview_en": f"Your interview is {slot}." if slot else "Your interview is not scheduled yet.",
            "interview_es_usted": f"Su entrevista es el {slot_es}." if slot else "Su entrevista todavía no está programada.",
            "interview_es_tu": f"Tu entrevista es el {slot_es}." if slot else "Tu entrevista todavía no está programada.",
            "interview_ar": f"ميعاد المقابلة {slot_ar}." if slot else "لسه ميعاد المقابلة ما اتحددش.",
        }
        self.audit.record("case_data_shown", session=s.id, case=s.verified_case, fields=["status"])
        return Reply(say("status", s.style, case_id=case["case_id"], app_date=case["application_date"],
                         n_docs=case["n_docs"], **interview), "case_status", s.style, case_data_shown=True)

    def _offer_slots(self, s: Session) -> Reply:
        day, slots = TODAY, []
        while len(slots) < 3:
            day += timedelta(days=1)
            if day.weekday() < 5:
                for hour in ("9:00 AM", "1:30 PM"):
                    label = f"{day:%a %b} {day.day}, {hour}"
                    if label not in self.calendar and len(slots) < 3:
                        slots.append(label)
        s.offered_slots = slots
        listing = " ".join(f"{i + 1}) {slot_label(slot, s.style.lang).rstrip('.')}." for i, slot in enumerate(slots))
        return Reply(say("slots", s.style, slots=listing), "offer_slots", s.style, slots=slots)

    def _book(self, s: Session, index: int) -> Reply:
        if s.verified_case is None or not 0 <= index < len(s.offered_slots):
            return Reply(say("clarify", s.style), "clarify", s.style)
        slot = s.offered_slots[index]
        case = self.cases.get(s.verified_case)
        with self._lock:   # check and take the slot in one step, so two callers cannot both get it
            taken = slot in self.calendar
            if not taken:
                self.calendar[slot] = {"case": s.verified_case, "with": "caseworker", "mode": "phone"}
                case["interview"] = slot
        if taken:
            self.audit.record("slot_taken", session=s.id, case=s.verified_case, slot=slot)
            return self._offer_slots(s)
        s.offered_slots = []
        for channel in ("sms", "email"):
            self.outbox.append({"channel": channel, "to": case["phone"] if channel == "sms" else "on-file email",
                                "kind": "interview_confirmation", "case": case["case_id"], "slot": slot,
                                "delivered": False})
        self.audit.record("interview_booked", session=s.id, case=case["case_id"], slot=slot)
        return Reply(say("booked", s.style, slot=slot_label(slot, s.style.lang)), "interview_booked", s.style,
                     case_data_shown=True,
                     # No case id in either call: the server already holds which case this session proved.
                     tool_calls=[{"name": "book_interview", "type": "webhook", "params": {"slot": slot}},
                                 {"name": "send_confirmation", "type": "webhook",
                                  "params": {"channels": ["sms", "email"]}}])

    # ----- handoff -----
    def _handoff(self, s: Session, reason: str) -> Reply:
        s.ended = True
        lang = s.style.lang if s.style else "en"
        extra = HANDOFF_EXTRA.get(reason, {}).get(lang, "")
        text = say("handoff", s.style, extra=extra).strip()
        self.audit.record("handoff", session=s.id, reason=reason, case=s.verified_case)
        return Reply(text, "handoff", s.style, tool_calls=[{
            "name": "transfer_to_number", "type": "system",
            "params": {"transfer_number": self.transfer_number, "client_message": text,
                       "agent_message": f"Transfer reason: {reason}. Language: {lang}, register: "
                                        f"{s.style.register if s.style else 'n/a'}. "
                                        f"Verified case: {s.verified_case or 'none'}."}}])
