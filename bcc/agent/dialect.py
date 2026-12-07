"""Read how the person talks, so the reply can talk the same way.

Three things are mirrored, and only from the person's own words:
  * language (English / Spanish),
  * register in Spanish: tú, usted or vos (voseo). With no signal, usted,
    the respectful default; informal regional slang implies tú;
  * the person's own words for money, work, the bus and the program
    ("lana", "chamba", "guagua", "food stamps"), reused in the reply.

It never adds slang the person did not use, and it does not imitate accents or
English dialects; for English it mirrors what the person calls things.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..lang import detect_language, english_evidence, fold

_VOSEO_VERBS = re.compile(r"\b(podés|tenés|querés|sabés|sos|necesitás|vivís|decís|pagás|trabajás|cobrás|"
                          r"estás|ayudás|mirá|fijate|decime|contame)\b", re.I)
_USTED = re.compile(r"\b(usted(es)?|disculpe|digame|dígame|oiga|perdone|senor|señor|senora|señora)\b|"
                    r"\bme puede\b|\ble pregunto\b|\bsabe usted\b", re.I)
_TU = re.compile(r"\b(tu|tú|te|oye|mira|puedes|sabes|tienes|quieres|ayudas|ayudame|ayúdame|dime|"
                 r"necesitas)\b", re.I)

REGIONS = {
    "rioplatense": ["che", "laburo", "guita", "colectivo", "bondi", "mango", "mangos"],
    "mexico": ["chamba", "lana", "feria", "ahorita", "camion", "camión", "chido", "orale", "órale", "jale"],
    "caribe": ["chavos", "pana", "guagua", "chevere", "chévere", "vaina", "concho"],
    "chile": ["pega", "cachai", "lucas", "luca", "fome", "micro"],
    "centroamerica": ["pisto", "chunche", "bus"],
}
CONCEPTS = {
    "money": ["lana", "feria", "plata", "chavos", "guita", "pisto", "lucas", "mangos", "dinero"],
    "job": ["chamba", "jale", "pega", "laburo", "trabajo", "empleo"],
    "bus": ["camión", "camion", "guagua", "colectivo", "bondi", "micro", "autobús", "autobus", "bus"],
    "program_es": ["cupones de comida", "cupones", "estampillas", "food stamps", "snap", "ebt"],
    "program_en": ["food stamps", "food stamp", "ebt", "snap", "food benefits"],
}
DEFAULT_TERMS = {"money": "dinero", "job": "trabajo", "bus": "autobús", "program_es": "SNAP (cupones de comida)",
                 "program_en": "SNAP"}


@dataclass
class Style:
    lang: str = "en"
    register: str = "neutral"     # neutral (en) | tu | usted | vos
    region: str | None = None
    terms: dict = field(default_factory=dict)

    def term(self, concept: str) -> str:
        return self.terms.get(concept, DEFAULT_TERMS[concept])

    @property
    def key(self) -> str:
        return "en" if self.lang == "en" else f"es_{self.register}"


def _words(text: str) -> set:
    return set(re.findall(r"[a-záéíóúñü]+", text.lower()))


def detect_style(text: str, prior: Style | None = None) -> Style:
    lang = detect_language(text)
    # Short replies ("la primera", "sí", "1") carry too few words to detect a language. Once a
    # conversation is in Spanish it stays Spanish unless the person clearly switches to English.
    if prior and prior.lang == "es" and lang == "en" and english_evidence(text) < 2:
        lang = "es"
    words = _words(text)
    folded = fold(text)
    region = None
    for name, lexicon in REGIONS.items():
        if any(fold(w) in {fold(x) for x in words} for w in lexicon):
            region = name
            break
    terms = dict(prior.terms) if prior else {}
    low = text.lower()
    for concept, options in CONCEPTS.items():
        for option in options:
            if re.search(rf"\b{re.escape(option)}\b", low) or (
                    " " not in option and fold(option) in {fold(w) for w in words}):
                terms[concept] = option
                break
    if lang == "en":
        return Style("en", "neutral", None, terms)
    if _VOSEO_VERBS.search(text) or re.search(r"\b(vos|che)\b", folded):
        register = "vos"
        region = region or ("rioplatense" if re.search(r"\bche\b", folded) else None)
    elif _USTED.search(text):
        register = "usted"
    elif _TU.search(text):
        register = "tu"
    elif region:
        register = "tu"          # regional slang with no other signal reads informal
    elif prior and prior.lang == "es":
        register = prior.register
    else:
        register = "usted"
    if prior and prior.lang == "es" and region is None:
        region = prior.region
    return Style("es", register, region, terms)
