"""Small direct ElevenLabs client (stdlib only), for what OpenRouter does not offer.

OpenRouter serves Scribe v2. Scribe v3 and keyterm prompting (a list of words the
transcriber should listen for) need the direct API:
POST https://api.elevenlabs.io/v1/speech-to-text (multipart), GET /v1/user/subscription.
Checked against ElevenLabs' API reference on 2026-12-08.

- The key comes from ELEVENLABS_API_KEY. `load_env` can read it from the project's
  git-ignored .env file; the key is never written to a log or an error message.
- Keyterm limits (1000 terms, 50 characters and 5 words each) are checked before any call.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path

from .openrouter import _urllib_transport, local_only

BASE = "https://api.elevenlabs.io"
MAX_KEYTERMS, MAX_KEYTERM_CHARS, MAX_KEYTERM_WORDS = 1000, 50, 5


class ElevenLabsError(RuntimeError):
    pass


_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", re.IGNORECASE)


def child_env(env: dict | None = None) -> dict:
    """A copy of the environment for a helper program (ffmpeg, a test run) with every secret removed.

    `load_env` puts API keys into this process's environment, and a child process inherits all of
    it unless told otherwise. A helper that only converts audio has no use for them."""
    source = os.environ if env is None else env
    return {name: value for name, value in source.items() if not _SECRET_NAME.search(name)}


def load_env(path: Path | str) -> list[str]:
    """Read KEY=VALUE lines into os.environ without overriding what the shell already set.

    Returns the names it set (never the values). A missing file is not an error. Start helper
    programs with `env=child_env()` so they do not inherit what this loaded."""
    path = Path(path)
    if not path.exists():
        return []
    loaded = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        name, _, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if name and name not in os.environ:
            os.environ[name] = value
            loaded.append(name)
    return loaded


def vocabulary_keyterms() -> list[str]:
    """Every word in the agent's own dialect vocabulary, in a stable order, without duplicates.

    This is the list a deployed agent would hand the transcriber: product data, not test answers."""
    from .agent.dialect import CONCEPTS, CONCEPTS_AR, REGIONS
    seen: dict[str, None] = {}
    for group in (REGIONS, CONCEPTS, CONCEPTS_AR):
        for words in group.values():
            for w in words:
                seen.setdefault(w, None)
    return list(seen)


def _check_keyterms(keyterms: list[str]) -> None:
    if len(keyterms) > MAX_KEYTERMS:
        raise ValueError(f"{len(keyterms)} keyterms; the API allows {MAX_KEYTERMS}")
    for k in keyterms:
        if not k.strip() or len(k) > MAX_KEYTERM_CHARS or len(k.split()) > MAX_KEYTERM_WORDS:
            raise ValueError(f"keyterm {k!r} breaks the limits ({MAX_KEYTERM_CHARS} characters, "
                             f"{MAX_KEYTERM_WORDS} words)")


def _multipart(fields: list[tuple[str, str]], file_name: str, file_bytes: bytes,
               content_type: str) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    out = bytearray()
    for name, value in fields:
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n").encode()
        out += value.encode("utf-8") + b"\r\n"
    out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{file_name}\"\r\n"
            f"Content-Type: {content_type}\r\n\r\n").encode()
    out += file_bytes + b"\r\n" + f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


class ElevenLabsClient:
    def __init__(self, api_key: str | None = None, transport=None):
        self._key = api_key
        self._transport = transport or _urllib_transport
        self.calls = 0

    def __repr__(self) -> str:
        return f"ElevenLabsClient(calls={self.calls})"

    def _resolve_key(self) -> str:
        if local_only():
            raise ElevenLabsError("BCC_LOCAL_ONLY is set: no audio or text may leave this machine")
        key = self._key if self._key is not None else os.environ.get("ELEVENLABS_API_KEY")
        if not key:
            raise ElevenLabsError("ELEVENLABS_API_KEY is not set; this feature needs a direct ElevenLabs key")
        return key

    def _call(self, method: str, path: str, headers: dict, body: bytes | None) -> dict:
        key = self._resolve_key()
        status, _, resp = self._transport(method, BASE + path, {"xi-api-key": key, **headers}, body)
        self.calls += 1
        if status != 200:
            detail = resp[:300].decode("utf-8", "replace").replace(key, "[key]")
            raise ElevenLabsError(f"ElevenLabs {path} returned HTTP {status}: {detail}")
        return json.loads(resp)

    def transcribe(self, audio: bytes, model: str = "scribe_v3", language: str | None = None,
                   keyterms: list[str] | None = None, fmt: str = "mp3") -> str:
        keyterms = list(keyterms or [])
        _check_keyterms(keyterms)
        self._resolve_key()
        fields = [("model_id", model), ("tag_audio_events", "false")]
        if language:
            fields.append(("language_code", language))
        fields += [("keyterms", k) for k in keyterms]
        body, ctype = _multipart(fields, f"audio.{fmt}", audio, f"audio/{'mpeg' if fmt == 'mp3' else fmt}")
        return self._call("POST", "/v1/speech-to-text", {"Content-Type": ctype}, body)["text"].strip()

    def credits_used(self) -> int:
        """Credits used so far this billing period. Diff it around a run to get its cost."""
        return int(self._call("GET", "/v1/user/subscription", {}, None)["character_count"])
