"""Read how the person talks, so the reply can talk the same way.

Three things are mirrored, and only from the person's own words:
  * language (English / Spanish / Arabic),
  * register in Spanish: tú, usted or vos (voseo). With no signal, usted,
    the respectful default; informal regional slang implies tú;
  * the person's own words for money, work, the bus and the program
    ("lana", "chamba", "guagua", "food stamps"), reused in the reply.

It never adds slang the person did not use, and it does not imitate accents or
English dialects; for English it mirrors what the person calls things.

Arabic replies are in Egyptian colloquial (Masri), always polite with حضرتك and phrased so
they do not assume the caller is a man or a woman. Masri is the one Arabic variety served;
a caller writing formal or another dialect's Arabic gets the same replies (region None).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..lang import detect_language, egyptian_markers, english_evidence, fold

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
# Arabic words are matched in folded spelling with the attached prefixes Arabic writes as part
# of the word (ال "the", و "and", ب "with", ل "for", ف "so"), and stored as listed here.
CONCEPTS_AR = {
    "money_ar": ["فلوس", "قرشين", "مصاري", "مصريات"],
    "job_ar": ["شغلانة", "وظيفة", "شغل"],
    "program_ar": ["كوبونات الأكل", "كوبونات أكل", "فود ستامبس", "فود ستامب", "سناب", "كوبونات"],
}
# Egyptian callers often say the English program names inside Arabic, and transcribers write them
# in Latin letters ("عايز أقدم على Snap"). Each Latin form maps to the caller's word in Arabic
# script, so the Arabic reply still uses it. Longest first, so "food stamps" wins over "food stamp".
LATIN_LOANWORDS_AR = {"program_ar": {"food stamps": "فود ستامبس", "food stamp": "فود ستامب", "snap": "سناب"}}
DEFAULT_TERMS = {"money": "dinero", "job": "trabajo", "bus": "autobús", "program_es": "SNAP (cupones de comida)",
                 "program_en": "SNAP", "money_ar": "فلوس", "job_ar": "شغل", "program_ar": "سناب (كوبونات الأكل)"}
_AR_PREFIX = "(?:وال|بال|فال|لل|ال|و|ب|ف|ل)?"


def _arabic_terms(text: str) -> dict:
    folded, found = fold(text), {}
    for concept, options in CONCEPTS_AR.items():
        for option in options:
            words = [_AR_PREFIX + re.escape(w) for w in fold(option).split()]
            if re.search(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", folded):
                found[concept] = option
                break
    low = text.lower()
    for concept, forms in LATIN_LOANWORDS_AR.items():
        if concept in found:
            continue          # the caller's Arabic-script word wins
        for latin, arabic in forms.items():
            if re.search(r"(?<![a-z])" + r"\s+".join(map(re.escape, latin.split())) + r"(?![a-z])", low):
                found[concept] = arabic
                break
    return found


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
        if self.lang == "ar":
            return "ar_eg"
        return "en" if self.lang == "en" else f"es_{self.register}"


def _words(text: str) -> set:
    return set(re.findall(r"[a-záéíóúñü]+", text.lower()))


def detect_style(text: str, prior: Style | None = None) -> Style:
    lang = detect_language(text)
    # Short replies ("la primera", "sí", "1", "C-1004") carry too few words to detect a language.
    # Once a conversation is in Spanish or Arabic it stays there unless the person clearly
    # switches to English.
    if prior and prior.lang in ("es", "ar") and lang == "en" and english_evidence(text) < 2:
        lang = prior.lang
    if lang == "ar":
        terms = dict(prior.terms) if prior else {}
        terms.update(_arabic_terms(text))
        region = "egypt" if egyptian_markers(text) else (prior.region if prior and prior.lang == "ar" else None)
        return Style("ar", "hadritak", region, terms)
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
