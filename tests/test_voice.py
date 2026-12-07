"""Voice profiles and the bake-off's scoring helpers (no network)."""
from bcc.agent.dialect import detect_style
from bcc.voice import profile_for
from eval.voice_bakeoff import parse_label, verdict, wer


def test_profile_follows_detected_region_and_register():
    p = profile_for(detect_style("Che, ¿cómo hago para pedir la ayuda si me quedé sin laburo?"))
    assert p.region == "rioplatense" and "Buenos Aires" in p.instructions and "informally" in p.instructions
    p = profile_for(detect_style("Buenas tardes, ¿usted me podría decir cómo solicito los beneficios?"))
    assert p.region == "neutral" and "respectfully" in p.instructions
    assert profile_for(detect_style("How do I apply for SNAP?")).region == "en"


def test_wer_ignores_accents_punctuation_and_digit_spelling():
    assert wer("a las diez de la mañana.", "A las 10 de la manana") == 0.0
    assert wer("uno dos tres cuatro", "uno dos cuatro") == 0.25


def test_parse_label_needs_exactly_one_label():
    assert parse_label("Chile.") == "chile"
    assert parse_label("mexico or caribe").startswith("unclear")


def test_verdict_excludes_same_vendor_judges_and_needs_a_majority():
    labels = {"gpt-audio": "chile", "qwen-omni": "chile", "mimo": "mexico", "muse": "chile", "gemini": "mexico"}
    assert verdict(labels, "google/gemini-3.8-flash-tts") == "chile"      # gemini's vote dropped
    split = {"gpt-audio": "chile", "qwen-omni": "mexico", "mimo": "caribe", "muse": "neutral", "gemini": "chile"}
    assert verdict(split, "elevenlabs/eleven-v3") == "no_majority"
