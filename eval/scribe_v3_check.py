"""Scribe v3 (direct ElevenLabs API) against Whisper and Scribe v2, on the voice-stack holdout.

Bars, variants and the decision rule were frozen first, in eval/thresholds.json "scribe_v3".
The input is the 138 caller clips already in .cache/voice_stack/ (46 caller lines x 3 voices),
so no speech is generated: only Scribe v3 transcription costs credits. The language-hint rule
matches reports/voice_stack_compare_after_fixes.json: no hint on a caller's first line (a live
call cannot know it yet), the script's language after that. Whisper and Scribe v2 are rescored
from the same cache in the same run, so every row is scored by the same code.

Usage: python -m eval.scribe_v3_check   (needs ELEVENLABS_API_KEY, read from .env if not set)
Writes reports/scribe_v3_check.json. Scribe v3 transcripts are cached next to the audio.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bcc.agent.dialect import LATIN_LOANWORDS_AR
from bcc.elevenlabs import ElevenLabsClient, load_env, vocabulary_keyterms
from bcc.openrouter import OpenRouterClient
from bcc.voice import _region, caller_speech_args
from eval.voice_stack_compare import (CACHE, STT, TTS, Timed, has_word, holdout_scripts, pct, run_agent,
                                      same_outcome, share)

ROOT = Path(__file__).resolve().parents[1]
V3 = {"scribe-v3": None, "scribe-v3+keyterms": "vocabulary"}


def cached_v3(client: ElevenLabsClient, audio: bytes, lang: str | None, keyterms: list[str],
              lat: list[float]) -> str:
    key = hashlib.sha256(b"scribe_v3" + audio + (lang or "").encode()
                         + json.dumps(keyterms, ensure_ascii=False).encode()).hexdigest()[:24]
    f = CACHE / f"{key}.v3.txt"
    if f.exists():
        return f.read_text(encoding="utf-8")
    t0 = time.perf_counter()
    try:
        text = client.transcribe(audio, model="scribe_v3", language=lang, keyterms=keyterms, fmt="mp3")
    except Exception as e:   # one failed clip is recorded, not fatal
        return f"__error__ {str(e)[:120]}"
    lat.append(time.perf_counter() - t0)
    f.write_text(text, encoding="utf-8")
    return text


def heard_word(word: str, text: str | None) -> bool:
    """The caller's dialect word is in the transcript, in Arabic script or in a Latin form the agent's
    own vocabulary maps to it (eval/thresholds.json "loanword_fix" heard_rule). No misspellings."""
    if has_word(word, text):
        return True
    latin = [lf for forms in LATIN_LOANWORDS_AR.values() for lf, ar in forms.items() if ar == word]
    return any(has_word(lf, text) for lf in latin)


def score(scripts: list[dict], heard: dict) -> dict:
    """Same agreement and dialect scoring as eval/voice_stack_compare.py, per transcriber."""
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        for stt in {k[0] for k in heard}:
            agree, by_lang, dh, dm, misses, errors = [], {}, [], [], [], 0
            for s in scripts:
                for tts in TTS:
                    lines = [heard[(stt, tts, s["id"], i)] for i in range(len(s["lines"]))]
                    errors += sum(x.startswith("__error__") for x in lines)
                    got, got_replies = run_agent(lines, tmp)
                    ok = same_outcome(s["typed"], got)
                    agree.append(ok)
                    by_lang.setdefault(s["lang"], []).append(ok)
                    if s.get("word"):
                        typed_style, style = s["replies"][0]["style"], got_replies[0]["style"]
                        h = heard_word(s["word"], lines[0])
                        dh.append(h)
                        dm.append(style.lang == typed_style.lang and style.register == typed_style.register
                                  and has_word(s["word"], got[0][1]))
                        if not h:
                            misses.append({"tts": tts, "word": s["word"], "said": s["lines"][0], "heard": lines[0]})
            out[stt] = {"spoken_agreement": share(agree),
                        "by_lang": {L: share(v) for L, v in sorted(by_lang.items())},
                        "dialect_word_heard": share(dh), "dialect_mirrored": share(dm),
                        "dialect_misses": misses, "clip_errors": errors}
    return out


# Cheapest first, as frozen in eval/thresholds.json "loanword_fix" decision_rule.
SCRIBE_BY_COST = ["elevenlabs/scribe-v2", "scribe-v3", "scribe-v3+keyterms"]


def passes_bars(s: dict, th: dict) -> bool:
    return (s["spoken_agreement"] >= th["spoken_agreement_min"]
            and s["dialect_word_heard"] >= th["dialect_word_heard_min"]
            and s["dialect_mirrored"] >= th["dialect_mirrored_min"] and s["clip_errors"] == 0)


def choose_default(passes: dict) -> str:
    """The cheapest passing Scribe becomes the default; with none passing, scribe-v2 stays."""
    for v in SCRIBE_BY_COST:
        if passes.get(v):
            return v
    return "elevenlabs/scribe-v2 (unchanged: no Scribe variant passed)"


def main(argv=None) -> int:
    th = json.loads((ROOT / "eval/thresholds.json").read_text(encoding="utf-8"))["scribe_v3"]
    load_env(ROOT / ".env")
    el = ElevenLabsClient()
    cached_only = Timed(OpenRouterClient(api_key=""))   # a cache miss fails loudly instead of paying
    scripts = holdout_scripts()
    with tempfile.TemporaryDirectory() as tmp:
        for s in scripts:
            s["typed"], s["replies"] = run_agent(s["lines"], tmp)
            s["region"] = _region(s["replies"][0]["style"])

    jobs = []   # (voice, script, line index, audio, language hint)
    for name, st in TTS.items():
        for s in scripts:
            for i, line in enumerate(s["lines"]):
                audio = cached_only.speech(st.tts_model, line, **caller_speech_args(
                    st, s["region"], s["lang"], female=s["female"]))
                jobs.append((name, s, i, audio, None if i == 0 else s["lang"]))

    heard = {}
    for m in STT:   # baselines, rescored from the cache only
        for name, s, i, audio, lang in jobs:
            heard[(m, name, s["id"], i)] = cached_only.transcribe(m, audio, TTS[name].fmt, lang)

    start, lat, spent = el.credits_used(), {}, {}
    terms = vocabulary_keyterms()
    with ThreadPoolExecutor(4) as pool:
        for variant, kt in V3.items():
            before = el.credits_used()
            if before - start > th["budget_credits"]:
                raise SystemExit(f"credit budget {th['budget_credits']} passed before {variant}")
            keyterms = terms if kt else []
            lat[variant] = []
            outs = list(pool.map(lambda j: cached_v3(el, j[3], j[4], keyterms, lat[variant]), jobs))
            for (name, s, i, _, _), text in zip(jobs, outs):
                heard[(variant, name, s["id"], i)] = text
            time.sleep(5)   # the credit counter lags the calls
            spent[variant] = el.credits_used() - before

    scores = score(scripts, heard)
    for v in V3:
        scores[v]["latency_s"] = {"p50": pct(lat[v], .5), "p95": pct(lat[v], .95), "n": len(lat[v])}
    passes = {v: passes_bars(scores[v], th) for v in scores}
    chosen = choose_default(passes)
    report = {"note": __doc__.strip().splitlines()[0], "thresholds": th,
              "corpus": {"scripts": len(scripts), "clips": len(jobs), "keyterms": len(terms)},
              "scores": scores, "passes": passes, "chosen": chosen,
              "credits": {"by_variant": spent, "total": sum(spent.values()),
                          "note": "0 means every transcript came from the cache"}}
    (ROOT / "reports/scribe_v3_check.json").write_text(json.dumps(report, indent=1, ensure_ascii=False),
                                                        encoding="utf-8")
    print(json.dumps({k: (v if k != "scores" else {m: {x: y for x, y in d.items() if x != "dialect_misses"}
                                                   for m, d in v.items()})
                      for k, v in report.items() if k != "thresholds"}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
