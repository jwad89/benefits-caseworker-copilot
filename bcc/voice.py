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


def instructions_for(region: str, register: str) -> str:
    if region == "en":
        return ("Speak in clear American English. " + TONE["neutral"])
    return f"Speak Spanish as {ACCENTS[region]}. {TONE.get(register, TONE['usted'])}"


def profile_for(style: Style, model: str = TTS_MODEL, voice: str = TTS_VOICE) -> VoiceProfile:
    if style.lang == "en":
        return VoiceProfile("en", model, voice, instructions_for("en", "neutral"))
    region = style.region if style.region in ACCENTS else "neutral"
    return VoiceProfile(region, model, voice, instructions_for(region, style.register))


def speak(client: OpenRouterClient, text: str, profile: VoiceProfile) -> bytes:
    audio, _ = client.speech(profile.model, text, voice=profile.voice, fmt=profile.fmt,
                             instructions=profile.instructions)
    return audio
