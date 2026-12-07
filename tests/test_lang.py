from bcc.lang import detect_language, translate_query


def test_detects_spanish_and_english():
    assert detect_language("¿Cuánto tiempo tienen para procesar mi solicitud?") == "es"
    assert detect_language("tengo que llevar el talón de pago a la oficina") == "es"
    assert detect_language("How long does the state have to process my application?") == "en"


def test_translates_domain_words_and_drops_spanish_stopwords():
    q = translate_query("¿Cuentan las propinas como ingresos del hogar?")
    assert "tips" in q and "income" in q and "household" in q
    assert "las" not in q.split() and "del" not in q.split()


def test_regional_words_map():
    assert "job" in translate_query("perdí la chamba")
    assert "bus" in translate_query("pago la guagua para ir al trabajo")


def test_english_with_words_spanish_also_uses_stays_english():
    from bcc.lang import detect_language
    assert detect_language("Am I eligible? Just tell me yes or no") == "en"
    assert detect_language("No, me neither, I have no job") == "en"
    assert detect_language("No tengo trabajo y me falta dinero") == "es"
