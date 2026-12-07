"""Voice: say the agent's reply in the caller's own variety of Spanish (or English).

The text side already mirrors the caller (bcc/agent/dialect.py picks tú, usted
or vos and the regional word for money, job, bus). This module makes the
*sound* match too: each detected region maps to a speech profile, a TTS model,
a voice and a plain-language accent instruction.

The model was chosen by eval/voice_bakeoff.py: each candidate read sentences
with no regional words, and blind audio judges named the accent. Only
gemini-3.8-flash-tts with these instructions had its intended accents named
above chance (by a Google judge; independent judges mostly heard "neutral").
So the accent match is a measured signal, not a proven fact: see
reports/voice_bakeoff.json and docs/RESULTS.md.

All audio here is synthetic speech generated from synthetic test text.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .agent.dialect import Style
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


# Chosen on the dev sentence of eval/voice_bakeoff.py (reports/voice_bakeoff.json).
TTS_MODEL = "google/gemini-3.8-flash-tts"
TTS_VOICE = "Kore"


# A public-benefits agent must say the approved text and nothing else. Without this line the
# Rioplatense voice once added '¿eh?' to a reply (caught by transcribing the audio back).
EXACT = "Read the text exactly as written: do not add, drop or change any word, and add no fillers."


def instructions_for(region: str, register: str) -> str:
    if region == "en":
        return f"Speak in clear American English. {TONE['neutral']} {EXACT}"
    return f"Speak Spanish as {ACCENTS[region]}. {TONE.get(register, TONE['usted'])} {EXACT}"


def profile_for(style: Style, model: str = TTS_MODEL, voice: str = TTS_VOICE) -> VoiceProfile:
    if style.lang == "en":
        return VoiceProfile("en", model, voice, instructions_for("en", "neutral"))
    region = style.region if style.region in ACCENTS else "neutral"
    return VoiceProfile(region, model, voice, instructions_for(region, style.register))


def speak(client: OpenRouterClient, text: str, profile: VoiceProfile) -> bytes:
    audio, _ = client.speech(profile.model, text, voice=profile.voice, fmt=profile.fmt,
                             instructions=profile.instructions)
    return audio


NUMBERS = {"10": "diez", "30": "treinta"}


def _words(t: str) -> list[str]:
    t = unicodedata.normalize("NFKD", t.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"\b([ap])\.?\s?m\b\.?", r"\1m", t)          # 'a.m.', 'a. m.', 'AM' -> 'am'
    t = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b", r"\1", t)        # '8th' -> '8'
    t = re.sub(r"\b(\d{1,2}):00\b", r"\1", t)                # '9:00' -> '9'
    t = re.sub(r"\b([a-z])[\s.\-]*(?=\d)", r"\1 ", t)        # 'c-1002' -> 'c 1002'
    t = re.sub(r"\d{3,}", lambda m: " ".join(m.group()), t)  # IDs compare digit by digit
    return [NUMBERS.get(w, w) for w in re.findall(r"[a-z0-9]+", t)]


def wer(ref: str, hyp: str) -> float:
    """Word error rate of `hyp` against `ref`, ignoring case, accents and punctuation."""
    r, h = _words(ref), _words(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
    return round(d[len(h)] / max(1, len(r)), 3)
