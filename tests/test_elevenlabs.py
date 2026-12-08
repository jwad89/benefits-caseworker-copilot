"""Direct ElevenLabs client: .env loading, the multipart transcription request, credit usage, no key leaks."""
import pytest

from bcc.elevenlabs import ElevenLabsClient, ElevenLabsError, load_env, vocabulary_keyterms


class FakeTransport:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def __call__(self, method, url, headers, body):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": body})
        return self.responses.pop(0)


def _fields(call):
    """Multipart form fields as (name, value) pairs, in order; file parts give their bytes."""
    boundary = call["headers"]["Content-Type"].split("boundary=")[1].encode()
    out = []
    for part in call["body"].split(b"--" + boundary)[1:-1]:
        head, _, value = part.strip(b"\r\n").partition(b"\r\n\r\n")
        name = head.split(b'name="')[1].split(b'"')[0].decode()
        out.append((name, value if b"filename=" in head else value.decode("utf-8")))
    return out


def test_load_env_reads_pairs_without_overriding(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text('# comment\nELEVENLABS_API_KEY="sk_abc"\nEXISTING=from_file\nexport OTHER=x\n\n', encoding="utf-8")
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.delenv("OTHER", raising=False)
    monkeypatch.setenv("EXISTING", "from_shell")
    loaded = load_env(f)
    import os
    assert os.environ["ELEVENLABS_API_KEY"] == "sk_abc"
    assert os.environ["EXISTING"] == "from_shell"          # the shell wins over the file
    assert os.environ["OTHER"] == "x"
    assert set(loaded) == {"ELEVENLABS_API_KEY", "OTHER"}  # names only, never values


def test_load_env_missing_file_is_a_no_op(tmp_path):
    assert load_env(tmp_path / "nope.env") == []


def test_transcribe_sends_multipart_with_repeated_keyterms():
    t = FakeTransport([(200, {}, b'{"text": " hola chamba ", "language_code": "spa"}')])
    c = ElevenLabsClient(api_key="sk_test", transport=t)
    out = c.transcribe(b"ID3audio", model="scribe_v3", language="es", keyterms=["chamba", "lana"], fmt="mp3")
    assert out == "hola chamba"
    call = t.calls[0]
    assert call["method"] == "POST" and call["url"] == "https://api.elevenlabs.io/v1/speech-to-text"
    assert call["headers"]["xi-api-key"] == "sk_test"
    fields = _fields(call)
    assert ("model_id", "scribe_v3") in fields and ("language_code", "es") in fields
    assert [v for k, v in fields if k == "keyterms"] == ["chamba", "lana"]
    assert ("file", b"ID3audio") in fields
    assert ("tag_audio_events", "false") in fields   # '(laughter)' tags would count as words


def test_transcribe_without_language_or_keyterms_omits_them():
    t = FakeTransport([(200, {}, b'{"text": "hi"}')])
    ElevenLabsClient(api_key="k", transport=t).transcribe(b"a", model="scribe_v3")
    names = [k for k, _ in _fields(t.calls[0])]
    assert "language_code" not in names and "keyterms" not in names


def test_keyterm_limits_are_enforced_before_any_call():
    t = FakeTransport([])
    c = ElevenLabsClient(api_key="k", transport=t)
    with pytest.raises(ValueError):
        c.transcribe(b"a", model="scribe_v3", keyterms=["x" * 51])
    with pytest.raises(ValueError):
        c.transcribe(b"a", model="scribe_v3", keyterms=["one two three four five six"])
    with pytest.raises(ValueError):
        c.transcribe(b"a", model="scribe_v3", keyterms=[f"w{i}" for i in range(1001)])
    assert t.calls == []


def test_missing_key_raises_without_calling(monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    t = FakeTransport([])
    with pytest.raises(ElevenLabsError, match="ELEVENLABS_API_KEY"):
        ElevenLabsClient(transport=t).transcribe(b"a", model="scribe_v3")
    assert t.calls == []


def test_http_error_never_echoes_the_key():
    t = FakeTransport([(401, {}, b'{"detail": "invalid key sk_secret_1"}')])
    with pytest.raises(ElevenLabsError) as e:
        ElevenLabsClient(api_key="sk_secret_1", transport=t).transcribe(b"a", model="scribe_v3")
    assert "sk_secret_1" not in str(e.value) and "401" in str(e.value)


def test_credits_used_reads_subscription_character_count():
    t = FakeTransport([(200, {}, b'{"tier": "starter", "character_count": 1234, "character_limit": 40000}')])
    c = ElevenLabsClient(api_key="k", transport=t)
    assert c.credits_used() == 1234
    assert t.calls[0]["method"] == "GET" and t.calls[0]["url"].endswith("/v1/user/subscription")


def test_vocabulary_keyterms_come_from_the_agent_lexicon_and_fit_the_limits():
    from bcc.agent.dialect import CONCEPTS, CONCEPTS_AR, REGIONS
    terms = vocabulary_keyterms()
    lexicon = {w for ws in [*REGIONS.values(), *CONCEPTS.values(), *CONCEPTS_AR.values()] for w in ws}
    assert set(terms) == lexicon
    assert len(terms) == len(set(terms)) <= 1000
    assert all(len(w) <= 50 and len(w.split()) <= 5 for w in terms)
    assert "سناب" in terms and "chamba" in terms
