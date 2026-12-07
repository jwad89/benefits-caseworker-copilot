"""Small OpenRouter client (stdlib only): speech, transcription, embeddings, audio-in chat.

Endpoints as documented by OpenRouter and checked live on 2026-12-07:
POST /audio/speech, POST /audio/transcriptions, POST /embeddings, POST /responses.

- The key comes from OPENROUTER_API_KEY and is never written to a file, a log
  or an error message.
- Embeddings are cached on disk by sha256(model + text), so the eval reruns
  offline and a recruiter without a key gets the same numbers.
- Every call's reported cost is added to `spent`, so a run can report what it cost.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://openrouter.ai/api/v1"


class OpenRouterError(RuntimeError):
    pass


def _urllib_transport(method, url, headers, body, timeout=180):
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


class OpenRouterClient:
    def __init__(self, api_key: str | None = None, transport=None, cache_dir: Path | None = None):
        self._key = api_key
        self._transport = transport or _urllib_transport
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.spent = 0.0
        self.calls = 0
        self._mem: dict[str, dict] = {}

    def __repr__(self) -> str:
        return f"OpenRouterClient(calls={self.calls}, spent=${self.spent:.4f})"

    def _resolve_key(self) -> str | None:
        # api_key="" means "no key on purpose" (offline runs); None means "read the environment".
        return self._key if self._key is not None else os.environ.get("OPENROUTER_API_KEY")

    @property
    def available(self) -> bool:
        return bool(self._resolve_key())

    def _post(self, path: str, payload: dict) -> tuple[dict, bytes]:
        key = self._resolve_key()
        if not key:
            raise OpenRouterError("OPENROUTER_API_KEY is not set; this feature needs an OpenRouter key")
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                   "X-Title": "benefits-caseworker-copilot (synthetic demo)"}
        status, resp_headers, body = self._transport("POST", BASE + path, headers, json.dumps(payload).encode())
        self.calls += 1
        if status != 200:
            detail = body[:300].decode("utf-8", "replace").replace(key, "[key]")
            raise OpenRouterError(f"OpenRouter {path} returned HTTP {status}: {detail}")
        return resp_headers, body

    def _get(self, path: str) -> dict:
        key = self._resolve_key()
        if not key:
            raise OpenRouterError("OPENROUTER_API_KEY is not set; this feature needs an OpenRouter key")
        status, _, body = self._transport("GET", BASE + path, {"Authorization": f"Bearer {key}"}, None)
        if status != 200:
            raise OpenRouterError(f"OpenRouter {path.split('?')[0]} returned HTTP {status}")
        return json.loads(body)

    def account_usage(self) -> float:
        """Total USD this key's account has used so far (GET /credits). Diff it around a run."""
        return float(self._get("/credits")["data"]["total_usage"])

    def _json(self, path: str, payload: dict) -> dict:
        _, body = self._post(path, payload)
        data = json.loads(body)
        self.spent += float((data.get("usage") or {}).get("cost") or 0.0)
        return data

    # ----- speech -----
    def speech(self, model: str, text: str, voice: str, fmt: str = "mp3",
               instructions: str | None = None, speed: float | None = None) -> tuple[bytes, str | None]:
        payload = {"model": model, "input": text, "voice": voice, "response_format": fmt}
        if instructions:
            payload["instructions"] = instructions
        if speed:
            payload["speed"] = speed
        headers, audio = self._post("/audio/speech", payload)
        return audio, {k.lower(): v for k, v in headers.items()}.get("x-generation-id")

    def transcribe(self, model: str, audio: bytes, fmt: str = "wav", language: str | None = None) -> str:
        payload = {"model": model, "input_audio": {"data": base64.b64encode(audio).decode(), "format": fmt}}
        if language:
            payload["language"] = language
        return self._json("/audio/transcriptions", payload)["text"].strip()

    # ----- audio understanding (used as an independent accent judge) -----
    def ask_about_audio(self, model: str, prompt: str, audio: bytes, fmt: str = "wav") -> str:
        data = self._json("/responses", {"model": model, "input": [{"role": "user", "content": [
            {"type": "input_text", "text": prompt},
            {"type": "input_audio", "input_audio": {"data": base64.b64encode(audio).decode(), "format": fmt}}]}]})
        parts = [c.get("text", "") for item in data.get("output", []) if item.get("type") == "message"
                 for c in item.get("content") or [] if c.get("type") == "output_text"]
        return "".join(parts).strip()

    # ----- embeddings, cached -----
    def _cache_file(self, model: str) -> Path | None:
        if not self.cache_dir:
            return None
        return self.cache_dir / (model.replace("/", "__").replace("@", "_d") + ".jsonl")

    def _load_cache(self, model: str) -> dict:
        """Parsed once per model, then kept in memory; embed() adds new rows to it."""
        if model in self._mem:
            return self._mem[model]
        f = self._cache_file(model)
        out = self._mem[model] = {}
        if f and f.exists():
            for line in f.read_text(encoding="utf-8").splitlines():
                if line:
                    row = json.loads(line)
                    raw = base64.b64decode(row["f16"])
                    out[row["h"]] = list(struct.unpack(f"<{len(raw) // 2}e", raw))
        return out

    def embed(self, model: str, texts: list[str], batch: int = 64,
              dimensions: int | None = None) -> list[list[float]]:
        """Vectors for texts, from the cache when present. Stored as float16 to keep the cache small."""
        mk = f"{model}@{dimensions}" if dimensions else model   # vector size is part of the cache key
        h = lambda t: hashlib.sha256(f"{mk}\n{t}".encode()).hexdigest()
        cache = self._load_cache(mk)
        missing = list(dict.fromkeys(t for t in texts if h(t) not in cache))
        new_rows = []
        for i in range(0, len(missing), batch):
            chunk = missing[i:i + batch]
            payload = {"model": model, "input": chunk}
            if dimensions:
                payload["dimensions"] = dimensions
            data = self._json("/embeddings", payload)
            for item in sorted(data["data"], key=lambda d: d["index"]):
                packed = struct.pack(f"<{len(item['embedding'])}e", *item["embedding"])
                cache[h(chunk[item["index"]])] = list(struct.unpack(f"<{len(packed) // 2}e", packed))
                new_rows.append({"h": h(chunk[item["index"]]), "f16": base64.b64encode(packed).decode()})
        f = self._cache_file(mk)
        if f and new_rows:
            f.parent.mkdir(parents=True, exist_ok=True)
            with f.open("a", encoding="utf-8") as fh:
                for row in new_rows:
                    fh.write(json.dumps(row) + "\n")
        return [cache[h(t)] for t in texts]

    def cached_only(self, model: str, texts: list[str], dimensions: int | None = None) -> list[list[float]] | None:
        """Vectors from the cache alone, or None if any text is missing (no network)."""
        mk = f"{model}@{dimensions}" if dimensions else model
        cache = self._load_cache(mk)
        keys = [hashlib.sha256(f"{mk}\n{t}".encode()).hexdigest() for t in texts]
        return [cache[k] for k in keys] if all(k in cache for k in keys) else None
