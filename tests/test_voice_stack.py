"""The voice-stack comparison's corpus and scoring rules (no network)."""
import tempfile

from eval.voice_stack_compare import decide, holdout_scripts, pct, referee_wer, run_agent, same_outcome


def test_corpus_is_the_frozen_holdout_in_three_languages():
    scripts = holdout_scripts()
    langs = {s["lang"] for s in scripts}
    assert langs == {"en", "es", "ar"}
    assert len(scripts) == 12 + 6 + 6 + 3 + 6 + 3
    assert not any(s["female"] for s in scripts if s["lang"] != "ar")   # held-out Arabic callers are all masculine
    assert all(s["id"].split("_")[0] in ("dialect", "identity", "handoff") for s in scripts)


def test_typed_runs_are_deterministic_so_agreement_means_something():
    # The verification code is random, but it is never read aloud in a reply.
    for s in holdout_scripts():
        with tempfile.TemporaryDirectory() as tmp:
            a, _ = run_agent(s["lines"], tmp)
            b, _ = run_agent(s["lines"], tmp)
        assert a == b, s["id"]


def test_referee_wer_counts_a_word_wrong_only_when_both_referees_miss_it():
    ref = "la entrevista es el martes"
    assert referee_wer(ref, {"a": "la entrevista es el martes", "b": "la entrevista es martes"}) == 0.0
    assert referee_wer(ref, {"a": "la entrevista martes", "b": "la entrevista es martes"}) == 0.2
    assert referee_wer(ref, {"a": None, "b": None}) is None


def test_decide_prefers_lower_worst_error_then_latency():
    s = lambda w, lat: {"reply_wer_max": {"en": 0.0, "es": w, "ar": w}, "latency_s": {"p50": lat}}
    assert decide({"eleven-v4": s(0.05, 3.0), "eleven-v4-turbo": s(0.12, 1.0), "gemini": s(0.0, 9)}) == "eleven-v4"
    assert decide({"eleven-v4": s(0.05, 3.0), "eleven-v4-turbo": s(0.06, 1.0)}) == "eleven-v4-turbo"


def test_helpers():
    assert same_outcome([("a", "x")], [("a", "x")]) and not same_outcome([("a", "x")], [("a", "y")])
    assert pct([1, 2, 3, 4, 5], 0.5) == 3 and pct([], 0.5) is None


def test_has_word_finds_dialect_words_across_spelling_variants():
    from eval.voice_stack_compare import has_word
    assert has_word("guita", "Decime cómo solicitar, che, que no tengo GUITA.")
    assert has_word("cupones de comida", "¿Cómo solicito los cupones de comida?")
    assert not has_word("cupones de comida", "los cupones para comida")
    assert has_word("كوبونات الأكل", "عايز اقدم علي كوبونات الاكل")     # hamza dropped by STT
    assert not has_word("شغل", "مفيش شغلانة")                          # whole words only
    assert not has_word("pisto", None)


def test_dialect_rows_carry_the_callers_word_and_register():
    rows = [s for s in holdout_scripts() if s.get("word")]
    assert {"guita", "pisto", "jale", "feria"} <= {s["word"] for s in rows}
    assert any(s["lang"] == "ar" for s in rows) and all(s["register"] for s in rows)


def test_native_check_is_inconclusive_when_judges_miss_the_foreign_control():
    from eval.voice_native_check import candidates, score
    th = {"control_foreign_min": 0.75, "native_share_min": 0.75}
    row = lambda c, v, lang="es": {"lang": lang, "candidate": c, "verdict": v}
    good = [row("control-foreign", "foreign"), row("control-foreign", "foreign"),
            row("eleven-v4", "native"), row("eleven-v4", "foreign")]
    s = score(good, th)["es"]
    assert s["conclusive"] and s["candidates"]["eleven-v4"]["pass"] is False      # 1 of 2 native
    bad = [row("control-foreign", "native"), row("control-foreign", "foreign"), row("eleven-v4", "native")]
    assert score(bad, th)["es"]["candidates"]["eleven-v4"]["pass"] == "inconclusive"
    assert candidates("ar")["eleven-v4"]["voice"] == "george" and "American" in candidates("ar")["control-foreign"]["instructions"]


def test_every_dialect_rows_own_typed_line_contains_its_word():
    # Sanity check for the metric itself: the typed script must pass before speech is scored.
    from eval.voice_stack_compare import has_word
    for s in holdout_scripts():
        if s.get("word"):
            assert has_word(s["word"], s["lines"][0]), (s["id"], s["word"])
    assert has_word("فلوس", "والفلوس مش مكفية") and not has_word("فلوس", "الفلوسات")


def test_scribe_v3_scoring_counts_agreement_and_dialect_words():
    from eval.scribe_v3_check import score
    from eval.voice_stack_compare import TTS
    scripts = [s for s in holdout_scripts() if s["id"] in ("dialect_ar_0", "handoff_0")]
    with tempfile.TemporaryDirectory() as tmp:
        for s in scripts:
            s["typed"], s["replies"] = run_agent(s["lines"], tmp)
    heard = {}
    for s in scripts:
        for tts in TTS:
            for i, line in enumerate(s["lines"]):
                heard[("exact", tts, s["id"], i)] = line
                # the caller's word written in Latin letters, the way Scribe writes Arabic loanwords
                heard[("latin", tts, s["id"], i)] = line.replace(s.get("word") or "\0", "food coupons")
    out = score(scripts, heard)
    assert out["exact"]["spoken_agreement"] == 1.0 and out["exact"]["dialect_word_heard"] == 1.0
    assert out["latin"]["dialect_word_heard"] == 0.0 and len(out["latin"]["dialect_misses"]) == len(TTS)
    assert out["exact"]["clip_errors"] == 0


def test_heard_word_accepts_the_agents_latin_form_of_an_arabic_loanword():
    from eval.scribe_v3_check import heard_word
    assert heard_word("سناب", "ممكن تساعدني أقدم على Snap؟")
    assert heard_word("فود ستامبس", "عايز أملى طلب الـ food stamps.")
    assert heard_word("سناب", "عايز أقدم على سناب")
    assert not heard_word("سناب", "بعتلك snapshot")
    assert not heard_word("فود ستامبس", "عايز أملى طلب الفوتستامبس")   # misspellings are not mapped
    assert not heard_word("guita", "no tengo plata")


def test_default_transcriber_is_the_cheapest_passing_scribe():
    from eval.scribe_v3_check import choose_default, passes_bars
    th = {"spoken_agreement_min": 0.85, "dialect_word_heard_min": 0.9, "dialect_mirrored_min": 0.9}
    ok = {"spoken_agreement": 0.9, "dialect_word_heard": 0.95, "dialect_mirrored": 0.95, "clip_errors": 0}
    assert passes_bars(ok, th) and not passes_bars({**ok, "clip_errors": 1}, th)
    assert choose_default({"elevenlabs/scribe-v2": True, "scribe-v3": True}) == "elevenlabs/scribe-v2"
    assert choose_default({"elevenlabs/scribe-v2": False, "scribe-v3": True}) == "scribe-v3"
    assert choose_default({"openai/whisper-large-v3": True}).startswith("elevenlabs/scribe-v2 (unchanged")
