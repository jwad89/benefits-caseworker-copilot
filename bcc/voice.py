"""Voice: say the agent's reply in the caller's own variety of Spanish, in Egyptian Arabic, or in English.

The text side already mirrors the caller (bcc/agent/dialect.py picks tú, usted
or vos and the regional word for money, job, bus). This module makes the
*sound* match too: each detected region maps to a speech profile, a TTS model,
a voice and a plain-language accent instruction.

Two stacks, chosen with --stack (default: elevenlabs, owner direction 2026-12-07):
- elevenlabs: ElevenLabs speech (eleven-v4 family) and Scribe v2 transcription, both
  through OpenRouter. OpenRouter exposes ElevenLabs' 21 preset voices and no
  'instructions' field; ElevenLabs' docs say the accent comes from the voice. So
  the reply *text* still mirrors the caller's region, but the voice cannot be
  told to sound Rioplatense or Cairene (VoiceProfile.accent_steered is False).
- gemini-whisper: gemini-3.8-flash-tts steered by a written accent instruction,
  and Whisper large v3. In eval/voice_bakeoff.py only this set-up had its
  intended accents named above chance, by one judge from the same vendor.
eval/voice_stack_compare.py measures the two against each other: see
reports/voice_stack_compare.json and docs/RESULTS.md.

All audio here is synthetic speech generated from synthetic test text.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .agent.dialect import Style
from .lang import fold
from .openrouter import OpenRouterClient

REGIONS = ("rioplatense", "mexico", "caribe", "chile", "centroamerica", "neutral")

# What each region should sound like, in words a person (or a TTS model) understands.
ACCENTS = {
    "rioplatense": "a native speaker from Buenos Aires, Argentina, with a natural Rioplatense accent: "
                   "'ll' and 'y' pronounced 'sh' (sheísmo), Italian-like intonation",
    "mexico": "a native speaker from Mexico City with a natural central Mexican accent: clear "
              "consonants, a gentle sing-song rise at the end of phrases",
    "caribe": "a native speaker from San Juan, Puerto Rico, with a natural Caribbean Spanish accent: "
              "softened or dropped final 's', relaxed consonants, quick rhythm",
    "chile": "a native speaker from Santiago, Chile, with a natural Chilean accent: aspirated 's', "
             "fast pace, the characteristic Chilean rising intonation",
    "centroamerica": "a native speaker from San Salvador, El Salvador, with a natural Central American "
                     "accent: soft aspirated 's', calm even pace",
    "neutral": "a native Latin American Spanish speaker with a clear, neutral accent, as used in "
               "news broadcasts across the Americas",
}
# Every Arabic reply is written in Egyptian colloquial (Masri), so every Arabic caller hears a Cairo voice.
ACCENT_EGYPT = ("Speak Egyptian Arabic (Masri) as a native speaker from Cairo, Egypt, with a natural Cairene "
                "accent: the letter jim said as a hard 'g', qaf said as a glottal stop, Egyptian intonation. "
                "Do not switch to Modern Standard Arabic pronunciation. Say Latin letters and numbers the way "
                "an Egyptian would in conversation.")
TONE = {
    "usted": "Speak warmly and respectfully, like a patient public-benefits caseworker.",
    "tu": "Speak warmly and informally, like a friendly caseworker talking to a neighbor.",
    "vos": "Speak warmly and informally, like a friendly caseworker talking to a neighbor.",
    "neutral": "Speak warmly and clearly, like a patient public-benefits caseworker.",
}


@dataclass(frozen=True)
class VoiceProfile:
    region: str
    model: str
    voice: str
    instructions: str | None
    fmt: str = "wav"
    accent_steered: bool = True


@dataclass(frozen=True)
class Stack:
    """One speech set-up: who speaks the agent's replies, who transcribes the caller."""
    name: str
    tts_model: str
    stt_model: str
    agent_voice: str
    agent_voice_ar: str      # male: the Arabic replies call the assistant مساعد (masculine)
    caller_voice: str        # synthetic callers, for the demo and the eval only
    caller_voice_f: str
    fmt: str
    steered: bool            # True: the TTS takes a written accent/tone instruction


# Chosen on the dev sentence of eval/voice_bakeoff.py (reports/voice_bakeoff.json).
TTS_MODEL = "google/gemini-3.8-flash-tts"
TTS_VOICE = "Kore"
TTS_VOICE_AR = "Charon"

STACKS = {
    # eleven-v4-turbo chosen by the frozen rule in eval/voice_stack_compare.py: same worst-case reply
    # error as eleven-v4 (reports/voice_stack_compare.json), lower median latency (0.91 s vs 1.37 s).
    "elevenlabs": Stack("elevenlabs", "elevenlabs/eleven-v4-turbo", "elevenlabs/scribe-v2",
                        agent_voice="sarah", agent_voice_ar="george", caller_voice="liam",
                        caller_voice_f="jessica", fmt="mp3", steered=False),
    "gemini-whisper": Stack("gemini-whisper", TTS_MODEL, "openai/whisper-large-v3",
                            agent_voice=TTS_VOICE, agent_voice_ar=TTS_VOICE_AR, caller_voice="Puck",
                            caller_voice_f="Aoede", fmt="wav", steered=True),
}
DEFAULT_STACK = "elevenlabs"


# A public-benefits agent must say the approved text and nothing else. Without this line the
# Rioplatense voice once added '¿eh?' to a reply (caught by transcribing the audio back).
EXACT = "Read the text exactly as written: do not add, drop or change any word, and add no fillers."


def instructions_for(region: str, register: str) -> str:
    if region == "egypt":
        return f"{ACCENT_EGYPT} {TONE['usted']} {EXACT}"
    if region == "en":
        return f"Speak in clear American English. {TONE['neutral']} {EXACT}"
    return f"Speak Spanish as {ACCENTS[region]}. {TONE.get(register, TONE['usted'])} {EXACT}"


def _region(style: Style) -> str:
    if style.lang in ("en", "ar"):
        return {"en": "en", "ar": "egypt"}[style.lang]
    return style.region if style.region in ACCENTS else "neutral"


def profile_for(style: Style, stack: str | Stack = DEFAULT_STACK, model: str | None = None) -> VoiceProfile:
    """How to speak a reply to this caller. `model` swaps the TTS model within the stack (eval use)."""
    st = STACKS[stack] if isinstance(stack, str) else stack
    region = _region(style)
    voice = st.agent_voice_ar if region == "egypt" else st.agent_voice
    instr = instructions_for(region, "neutral" if region == "en" else style.register) if st.steered else None
    return VoiceProfile(region, model or st.tts_model, voice, instr, st.fmt, accent_steered=st.steered)


def caller_instructions(region: str) -> str:
    if region == "en":
        return "Speak in clear American English, like someone calling a benefits office."
    if region == "egypt":
        return (ACCENT_EGYPT.replace("a native speaker", "a woman") +
                " Sound like a caller asking a benefits office for help. Read the text exactly as written.")
    return f"Speak Spanish as {ACCENTS[region]}. Sound like a caller asking a benefits office for help."


def caller_speech_args(stack: Stack, region: str, lang: str, female: bool = False) -> dict:
    """Keyword arguments for client.speech() for a synthetic caller in this stack."""
    return {"voice": stack.caller_voice_f if female else stack.caller_voice, "fmt": stack.fmt,
            "instructions": caller_instructions(region) if stack.steered else None}


def speak(client: OpenRouterClient, text: str, profile: VoiceProfile) -> bytes:
    audio, _ = client.speech(profile.model, text, voice=profile.voice, fmt=profile.fmt,
                             instructions=profile.instructions)
    return audio


# Number words -> digits, so '1)' and 'uno,' or 'One:' (a list read aloud) are the same word.
NUMBERS = {**{w: str(i) for i, w in enumerate(
    "cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince".split())},
    "una": "1", "veinte": "20", "treinta": "30",
    **{w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())},
    # English day and month abbreviations ('Tue Dec 8') are read in full.
    **dict(zip("mon tue wed thu fri sat sun".split(),
               "monday tuesday wednesday thursday friday saturday sunday".split())),
    **dict(zip("jan feb mar apr jun jul aug sep sept oct nov dec".split(),
               "january february march april june july august september september october november december".split()))}


def _said_times_and_dates(t: str) -> str:
    """Times and dates written in the reply and the same ones as a voice says them are one form:
    '9:00 a. m.' = 'nueve de la mañana', '1:30' = 'una y treinta' = 'واحدة ونص',
    '8 ديسمبر' = 'الثامن من ديسمبر'. Only exact equivalents: a different hour or day still differs."""
    from bcc.agent.service import _MONTH, _spoken_dates   # the agent's own reading of spoken dates
    t = _spoken_dates(t)
    t = re.sub(rf"(\d{{1,2}})\s+من\s+(?=(?:{_MONTH})(?![ء-ي]))", r"\1 ", t)   # '8 من ديسمبر' -> '8 ديسمبر'
    t = re.sub(r"\s+de\s+la\s+manana\b", " am", t)
    t = re.sub(r"\s+de\s+la\s+(?:tarde|noche)\b", " pm", t)
    t = re.sub(r"\s+y\s+(?:treinta|media)\b", " 30", t)                         # 'una y treinta' -> '1 30'
    return re.sub(r"\s+و\s?نصف?(?![ء-ي])", " 30", t)                              # 'واحده ونص' -> '1 30'
# Arabic number words (after fold: ة->ه, no hamza) said in slot times and dates -> digits, so a
# transcript that writes '9' where the reply said 'تسعة' is not counted as an error.
NUMBERS_AR = {"واحد": "1", "واحده": "1", "اتنين": "2", "اثنين": "2", "تلاته": "3", "ثلاثه": "3",
              "اربعه": "4", "اربع": "4", "خمسه": "5", "سته": "6", "سبعه": "7", "تمانيه": "8", "ثمانيه": "8",
              "تسعه": "9", "عشره": "10", "حداشر": "11", "اتناشر": "12", "نصف": "نص", "سي": "c",
              # formal spellings speech-to-text uses for the Egyptian words (after ث -> ت)
              "اتنان": "2", "الاربعاء": "الاربع", "التلاته": "التلات"}


def _ar_word(w: str) -> list[str]:
    if w in NUMBERS_AR:
        return [NUMBERS_AR[w]]
    if w.startswith("و") and (w[1:] in NUMBERS_AR or w[1:] in ("نص", "ربع")):   # 'ونص' == 'و نص'
        return ["و", NUMBERS_AR.get(w[1:], w[1:])]
    return [w]


def _words(t: str) -> list[str]:
    # Arabic spelling variants and digits; Egyptians say tha as 't', so STT's formal 'الثلاث'
    # for the spoken 'التلات' is the same word.
    t = fold(t).replace("\u062b", "\u062a")
    t = unicodedata.normalize("NFKD", t.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = _said_times_and_dates(t)
    t = re.sub(r"\b([ap])\.?\s?m\b\.?", r"\1m", t)          # 'a.m.', 'a. m.', 'AM' -> 'am'
    t = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b", r"\1", t)        # '8th' -> '8'
    t = re.sub(r"\b(\d{1,2}):00\b", r"\1", t)                # '9:00' -> '9'
    t = re.sub(r"\b([a-z])[\s.\-]*(?=\d)", r"\1 ", t)        # 'c-1002' -> 'c 1002'
    t = re.sub(r"\d{3,}", lambda m: " ".join(m.group()), t)  # IDs compare digit by digit
    out = []
    for w in re.findall(r"[a-z0-9]+|[\u0621-\u064a]+", t):
        out += _ar_word(w) if "\u0621" <= w[0] <= "\u064a" else [NUMBERS.get(w, w)]
    return out


def wer(ref: str, hyp: str) -> float:
    """Word error rate of `hyp` against `ref`, ignoring case, accents and punctuation."""
    r, h = _words(ref), _words(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
    return round(d[len(h)] / max(1, len(r)), 3)
