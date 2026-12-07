"""OpenRouter client: request shapes, caching, cost tracking, and that the key never leaks."""
import base64
import json

import pytest

from bcc.openrouter import OpenRouterClient, OpenRouterError


class FakeTransport:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def __call__(self, method, url, headers, body):
        self.calls.append({"method": method, "url": url, "headers": headers,
                           "body": json.loads(body) if body else None})
        return self.responses.pop(0)


def test_speech_sends_openai_style_body_and_returns_audio():
    t = FakeTransport([(200, {"X-Generation-Id": "gen-1"}, b"RIFFaudio")])
    c = OpenRouterClient(api_key="sk-test-123", transport=t)
    audio, gen = c.speech("google/gemini-3.8-flash-tts", "Hola", voice="Kore", fmt="wav", instructions="calm")
    assert audio == b"RIFFaudio" and gen == "gen-1"
    call = t.calls[0]
    assert call["url"].endswith("/audio/speech")
    assert call["body"] == {"model": "google/gemini-3.8-flash-tts", "input": "Hola", "voice": "Kore",
                            "response_format": "wav", "instructions": "calm"}
    assert call["headers"]["Authorization"] == "Bearer sk-test-123"


def test_transcribe_sends_base64_audio():
    t = FakeTransport([(200, {}, json.dumps({"text": " hola ", "usage": {"cost": 0.0001}}).encode())])
    c = OpenRouterClient(api_key="k", transport=t)
    assert c.transcribe("openai/whisper-large-v3", b"abc", fmt="wav", language="es") == "hola"
    body = t.calls[0]["body"]
    assert base64.b64decode(body["input_audio"]["data"]) == b"abc" and body["language"] == "es"
    assert c.spent == pytest.approx(0.0001)


def test_embed_uses_cache_and_only_sends_missing_texts(tmp_path):
    vec = lambda n: {"data": [{"index": i, "embedding": [float(i), 1.0]} for i in range(n)],
                     "usage": {"cost": 0.5}}
    t = FakeTransport([(200, {}, json.dumps(vec(2)).encode()), (200, {}, json.dumps(vec(1)).encode())])
    c = OpenRouterClient(api_key="k", transport=t, cache_dir=tmp_path)
    first = c.embed("m/e", ["a", "b"])
    again = c.embed("m/e", ["b", "a", "c"])
    assert t.calls[1]["body"]["input"] == ["c"]          # a and b came from the cache
    assert again[0] == first[1] and again[1] == first[0]
    assert c.spent == pytest.approx(1.0)


def test_errors_carry_status_but_never_the_key():
    t = FakeTransport([(402, {}, b'{"error":{"message":"Insufficient credits"}}')])
    c = OpenRouterClient(api_key="sk-secret-999", transport=t)
    with pytest.raises(OpenRouterError) as err:
        c.speech("m", "x", voice="v")
    assert "402" in str(err.value) and "Insufficient credits" in str(err.value)
    assert "sk-secret-999" not in str(err.value) and "sk-secret-999" not in repr(c)


def test_missing_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(OpenRouterError, match="OPENROUTER_API_KEY"):
        OpenRouterClient().speech("m", "x", voice="v")


def test_account_usage_reads_credits_endpoint():
    t = FakeTransport([(200, {}, json.dumps({"data": {"total_credits": 70, "total_usage": 52.5}}).encode())])
    c = OpenRouterClient(api_key="k", transport=t)
    assert c.account_usage() == 52.5
    assert t.calls[0]["method"] == "GET" and t.calls[0]["url"].endswith("/credits")


def test_ask_about_audio_returns_only_the_final_message_not_reasoning():
    body = {"output": [
        {"type": "reasoning", "summary": [{"type": "summary_text", "text": "**thinking** chile? mexico?"}],
         "content": [{"type": "reasoning_text", "text": "hmm chile"}]},
        {"type": "message", "content": [{"type": "output_text", "text": "rioplatense"}]}],
        "usage": {"cost": 0.001}}
    t = FakeTransport([(200, {}, json.dumps(body).encode())])
    c = OpenRouterClient(api_key="k", transport=t)
    assert c.ask_about_audio("m", "which accent?", b"x") == "rioplatense"
