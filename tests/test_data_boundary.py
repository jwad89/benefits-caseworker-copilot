"""What may leave the machine or land in a committed file (security review 2026-12-09: H4, M5, M6)."""
import json
import subprocess
import sys

import pytest

from bcc.dense import DenseIndex
from bcc.elevenlabs import ElevenLabsClient, ElevenLabsError, child_env
from bcc.openrouter import OpenRouterClient, OpenRouterError


class Transport:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, headers, body, timeout=180):
        payload = json.loads(body)
        self.calls.append(payload)
        data = [{"index": i, "embedding": [1.0, float(len(t))]} for i, t in enumerate(payload["input"])]
        return 200, {}, json.dumps({"data": data, "usage": {"cost": 0.0}}).encode()


CHUNK = {"title": "Rule", "subheadings": [], "text": "households that buy and cook together"}


def test_a_live_question_never_extends_the_committed_cache(tmp_path):
    t = Transport()
    client = OpenRouterClient(api_key="k", transport=t, cache_dir=tmp_path)
    index = DenseIndex([CHUNK], "m/e", client=client, build=True)        # the public rule text is cached
    cache_file = next(tmp_path.glob("*.jsonl"))
    before = cache_file.read_bytes()
    question = "my name is Ana Rivera, case C-1002, can my roommate apply separately?"
    assert index.query_vector(question) is not None
    assert cache_file.read_bytes() == before                             # nothing written for the caller's words
    assert client.cached_only("m/e", [question]) is None                 # and nothing kept in memory
    assert index.query_vector(question) is not None and len(t.calls) == 3   # asked again, fetched again


def test_the_evaluation_can_still_cache_its_public_questions(tmp_path):
    client = OpenRouterClient(api_key="k", transport=Transport(), cache_dir=tmp_path)
    index = DenseIndex([CHUNK], "m/e", client=client, build=True, persist_queries=True)
    index.query_vector("can roommates apply separately?")
    assert client.cached_only("m/e", ["can roommates apply separately?"]) is not None


def test_local_only_mode_sends_nothing_anywhere(tmp_path, monkeypatch):
    monkeypatch.setenv("BCC_LOCAL_ONLY", "1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k-env")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k-env")
    t = Transport()
    client = OpenRouterClient(api_key="k", transport=t, cache_dir=tmp_path)
    assert not client.available
    with pytest.raises(OpenRouterError):
        client.embed("m/e", ["caller words"])
    with pytest.raises(OpenRouterError):
        client.speech("m", "caller words", voice="v")
    with pytest.raises(ElevenLabsError, match="BCC_LOCAL_ONLY"):
        ElevenLabsClient(api_key="k", transport=t).credits_used()
    assert t.calls == []
    monkeypatch.setenv("BCC_LOCAL_ONLY", "0")
    assert OpenRouterClient(api_key="k", transport=t).available


def test_a_question_falls_back_to_local_search_in_local_only_mode(tmp_path, monkeypatch):
    t = Transport()
    client = OpenRouterClient(api_key="k", transport=t, cache_dir=tmp_path)
    index = DenseIndex([CHUNK], "m/e", client=client, build=True)
    monkeypatch.setenv("BCC_LOCAL_ONLY", "yes")
    calls = len(t.calls)
    assert index.query_vector("a caller's question") is None and index.misses == 1
    assert len(t.calls) == calls


def test_helper_programs_do_not_inherit_api_keys(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-not-for-children")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el-not-for-children")
    monkeypatch.setenv("BCC_WEBHOOK_SECRET", "also-not")
    monkeypatch.setenv("BCC_HARMLESS", "fine")
    env = child_env()
    assert env.get("BCC_HARMLESS") == "fine" and "PATH" in {k.upper() for k in env}
    assert not [k for k in env if "KEY" in k.upper() or "SECRET" in k.upper() or "TOKEN" in k.upper()]
    seen = subprocess.run([sys.executable, "-c", "import os, json; print(json.dumps(sorted(os.environ)))"],
                          env=env, capture_output=True, text=True, check=True).stdout
    assert "OPENROUTER_API_KEY" not in seen and "ELEVENLABS_API_KEY" not in seen and "BCC_HARMLESS" in seen


def test_ffmpeg_is_started_without_the_keys(tmp_path, monkeypatch):
    import bcc.voice_demo as vd
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-not-for-ffmpeg")
    seen = {}

    def fake_run(cmd, check, env):
        seen.update(env)

    monkeypatch.setattr(vd.shutil, "which", lambda name: "ffmpeg")
    monkeypatch.setattr(vd.subprocess, "run", fake_run)
    vd.to_mp3(b"RIFF....", tmp_path / "a.mp3")
    assert seen and "OPENROUTER_API_KEY" not in seen
