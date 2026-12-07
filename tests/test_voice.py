"""Voice profiles and the bake-off's scoring helpers (no network)."""
from bcc.agent.dialect import detect_style
from bcc.voice import profile_for
from eval.voice_bakeoff import parse_label, verdict, wer


def test_profile_follows_detected_region_and_register():
    p = profile_for(detect_style("Che, ¿cómo hago para pedir la ayuda si me quedé sin laburo?"), stack="gemini-whisper")
    assert p.region == "rioplatense" and "Buenos Aires" in p.instructions and "informally" in p.instructions
    p = profile_for(detect_style("Buenas tardes, ¿usted me podría decir cómo solicito los beneficios?"),
                    stack="gemini-whisper")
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


def test_spoken_text_expands_abbreviations_and_drops_citations():
    from bcc.voice_demo import spoken
    s = spoken("Done: your interview is Tue Dec 8, 9:00 AM. If you miss it (7 CFR 273.2(e)(3)).")
    assert "Tuesday, December 8, 9 a.m." in s and "CFR" not in s
    assert spoken("2) Wed Dec 9, 1:30 PM.") == "2) Wednesday, December 9, 1:30 p.m."
    assert spoken("martes 8 de diciembre, 9:00 a. m. (7 CFR 273.2(e)(3))") == "martes 8 de diciembre, 9:00 a. m."


def test_wer_treats_ordinals_and_am_pm_spellings_alike():
    assert wer("Tuesday, December 8, 9 a.m.", "Tuesday, December 8th, 9 AM") == 0.0


def test_wer_compares_case_ids_digit_by_digit():
    # STT writes the spoken ID 'C-1002' as 'C-1. 1-0-0-2': same digits, so no error.
    assert wer("your case C-1002 is pending", "your case C-1. 1-0-0-2 is pending") > 0  # extra '1'
    assert wer("your case C-1002 is pending", "your case C 1-0-0-2 is pending") == 0.0
    assert wer("su caso C-1004", "su caso C-1004") == 0.0
    assert wer("case C-1002", "case C-1003") > 0


def test_demo_caller_says_birth_dates_the_way_people_do():
    from bcc.voice_demo import english_date, spanish_date
    assert english_date("07/15/1986") == "July 15, 1986"
    assert spanish_date("10/06/1999") == "6 de octubre de 1999"


def test_arabic_callers_get_an_egyptian_voice_profile():
    from bcc.voice import TTS_VOICE_AR
    for text in ("أنا عايز أقدم إزاي؟", "أريد التقديم على برنامج المساعدة الغذائية"):
        p = profile_for(detect_style(text), stack="gemini-whisper")
        assert p.region == "egypt" and "Cairo" in p.instructions and "Egyptian Arabic" in p.instructions
        assert p.voice == TTS_VOICE_AR      # a male voice: the agent calls itself مساعد (masculine)
        assert "exactly as written" in p.instructions


def test_arabic_wer_folds_spelling_and_number_words():
    assert wer("الساعة تسعة الصبح", "الساعه 9 الصبح") == 0.0
    assert wer("يوم التلات", "يوم الثلاث") == 0.0          # Masri 't' for tha; STT writes the formal spelling
    assert wer("الساعة واحدة ونص الضهر", "الساعة ١ و نص الضهر") == 0.0
    assert wer("إزاي أقدّم على سناب؟", "ازاي اقدم علي سناب") == 0.0
    assert wer("القضية C-1004 تحت المراجعة", "القضية سي ١٠٠٤ تحت المراجعة") == 0.0
    assert wer("القضية تحت المراجعة", "القضية مقبولة") > 0


def test_arabic_bakeoff_labels_and_verdict():
    from eval.voice_bakeoff import LABELS_AR, parse_label
    assert parse_label("Egyptian.", LABELS_AR) == "egyptian"
    assert parse_label("Gulf or Levantine", LABELS_AR).startswith("unclear")
    assert parse_label("Modern Standard Arabic", LABELS_AR) == "msa"


def test_demo_has_egyptian_calls_and_renders_arabic_right_to_left():
    from bcc.voice_demo import SCRIPTS, arabic_date, render
    assert arabic_date("07/15/1986") == "15 يوليو 1986"
    ids = [s["id"] for s in SCRIPTS]
    assert "rio" in ids and "ar" not in ids and {"eg", "eg2"} <= set(ids)   # 'ar' no longer means Rioplatense
    turn = {"heard": "عايزة", "reply": "أهلاً بحضرتك", "tools": [], "voice_region": "egypt", "register": "hadritak",
            "caller_audio": "a.mp3", "agent_audio": "b.mp3"}
    page = render({"tts_model": "m", "stt_model": "s", "exact_transcripts": 1, "turns": 1,
                   "conversations": [{"id": "eg", "title": "t", "lang": "ar", "turns": [turn]}]})
    assert "<div class='reply' lang='ar' dir='rtl'>أهلاً بحضرتك</div>" in page


def test_elevenlabs_is_the_default_stack_and_gemini_whisper_stays_selectable():
    from bcc.voice import DEFAULT_STACK, STACKS
    assert DEFAULT_STACK == "elevenlabs"
    el, gw = STACKS["elevenlabs"], STACKS["gemini-whisper"]
    assert el.tts_model.startswith("elevenlabs/") and el.stt_model == "elevenlabs/scribe-v2" and el.fmt == "mp3"
    assert gw.tts_model == "google/gemini-3.8-flash-tts" and gw.stt_model == "openai/whisper-large-v3"


def test_elevenlabs_profile_sends_no_instructions_and_keeps_a_male_arabic_voice():
    # OpenRouter's ElevenLabs speech models take no 'instructions' field; the accent comes from the voice.
    from bcc.voice import STACKS
    p = profile_for(detect_style("Che, ¿vos me podés ayudar? No tengo laburo"))
    assert p.model == STACKS["elevenlabs"].tts_model and p.instructions is None and p.fmt == "mp3"
    assert p.region == "rioplatense" and not p.accent_steered      # text mirrors; the voice cannot
    ar = profile_for(detect_style("أنا عايز أقدم إزاي؟"))
    assert ar.voice == STACKS["elevenlabs"].agent_voice_ar == "george"   # male: the agent says مساعد
    assert profile_for(detect_style("hola"), stack="gemini-whisper").accent_steered


def test_caller_speech_args_follow_the_stack():
    from bcc.voice import STACKS, caller_speech_args
    g = caller_speech_args(STACKS["gemini-whisper"], "mexico", "es", female=False)
    assert g["voice"] == "Puck" and "Mexico City" in g["instructions"] and g["fmt"] == "wav"
    e = caller_speech_args(STACKS["elevenlabs"], "egypt", "ar", female=True)
    assert e == {"voice": STACKS["elevenlabs"].caller_voice_f, "fmt": "mp3", "instructions": None}


def test_wer_reads_times_and_dates_the_way_they_are_said():
    # Heard in the ElevenLabs demo (2026-12-07): the voice reads numbers naturally, with no instruction.
    from bcc.voice import wer
    es_ref = ("Elija un horario por número: 1) martes 8 de diciembre, 9:00 a. m. "
              "2) martes 8 de diciembre, 1:30 p. m. 3) miércoles 9 de diciembre, 9:00 a. m.")
    es_heard = ("Elija un horario por número: uno, martes 8 de diciembre, nueve de la mañana; dos, martes 8 de "
                "diciembre, una y treinta de la tarde; tres, miércoles 9 de diciembre, nueve de la mañana")
    assert wer(es_ref, es_heard) == 0
    ar_ref = "1) يوم التلات 8 ديسمبر، الساعة واحدة ونص الضهر. 2) يوم الأربع 9 ديسمبر، الساعة تسعة الصبح."
    ar_heard = "واحد، يوم التلات الثامن من ديسمبر، الساعة 1:30 الضهر. اثنان، يوم الأربعاء التاسع من ديسمبر، الساعة تسعة الصبح."
    assert wer(ar_ref, ar_heard) == 0
    assert wer("Tue Dec 8, 9:00 AM", "Tuesday, December 8th, 9:00 AM") == 0


def test_wer_still_counts_a_wrong_time_or_date():
    from bcc.voice import wer
    assert wer("martes 8 de diciembre, 9:00 a. m.", "martes 8 de diciembre, diez de la mañana") > 0
    assert wer("martes 8 de diciembre, 9:00 a. m.", "martes 8 de diciembre, nueve de la tarde") > 0
    assert wer("1:30 p. m.", "una y quince de la tarde") > 0
    assert wer("يوم التلات 8 ديسمبر", "يوم التلات التاسع من ديسمبر") > 0
    assert wer("الساعة واحدة ونص الضهر", "الساعة 2:30 الضهر") > 0
