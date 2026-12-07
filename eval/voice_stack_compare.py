"""Gemini speech + Whisper vs ElevenLabs speech + Scribe, on the same held-out calls.

Owner direction, 2026-12-07: "use elevenlabs instead and then run another set of evals
comparing the options implemented vs elevenlabs". The bars and the decision rule were
frozen first, in eval/thresholds.json "voice_stack", before this file existed.

Corpus: the HOLDOUT batches of eval/agent_scenarios.py (English, Spanish and Egyptian
Arabic). They were written for the text agent and never used for a voice choice.

What is measured, all through OpenRouter:
1. Spoken agreement (transcription). Each caller line is spoken by each TTS model, then
   transcribed by each STT model. The agent runs on what was heard. A script agrees when
   every turn's action and reply text equal the typed run's. Caller audio from all three
   voices is pooled, so an STT model is not scored only on its own vendor's voice.
2. Reply fidelity (speech). Every distinct agent reply from the typed runs is spoken by each
   TTS model with the agent's profile. Two referees from vendors other than both TTS vendors
   (Microsoft MAI Transcribe 2.5, OpenAI Whisper large v3) transcribe it. A clip's error is
   the lower of the two, so a word counts as wrong only when both referees miss it.
3. Latency: wall-clock seconds per call, measured from this machine, at 4 calls in parallel.
4. Cost: the account's usage before and after each phase, phases run one at a time.
5. Dialect (owner: "More concerned with dialect vs accent"). On the held-out rows that name the
   caller's own word (chamba, guita, pisto, شغلانة...): does transcription keep the word, does
   the agent keep the same language and register and reuse the word from the spoken input, and
   does an independent referee hear the word in each voice's reply.

A rerun reads every clip and transcript from the cache (no new speech calls) and keeps the
first run's latency and spend, which only uncached calls can measure.

Usage: python -m eval.voice_stack_compare     (needs OPENROUTER_API_KEY; about $3-6)
Writes reports/voice_stack_compare.json. Audio is cached in .cache/voice_stack/ (git-ignored).
All audio is synthetic speech from synthetic text.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from bcc.lang import detect_language
from bcc.openrouter import OpenRouterClient
from bcc.voice import STACKS, _region, _words, caller_speech_args, profile_for, wer
from bcc.voice_demo import spoken

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache/voice_stack"

TTS = {
    "gemini-3.8-flash-tts": STACKS["gemini-whisper"],
    "eleven-v4": replace(STACKS["elevenlabs"], tts_model="elevenlabs/eleven-v4"),
    "eleven-v4-turbo": STACKS["elevenlabs"],
}
STT = ["openai/whisper-large-v3", "elevenlabs/scribe-v2"]
REFEREES = ["microsoft/mai-transcribe-2.5", "openai/whisper-large-v3"]
FEMALE_AR = ("عايزة", "موافقة")   # the caller speaks of herself in the feminine


# ---------- pure helpers (tested offline) ----------
def holdout_scripts() -> list[dict]:
    from eval import agent_scenarios as A
    out = []
    for name in ("DIALECT", "DIALECT_AR"):
        for i, row in enumerate(getattr(A, name)["holdout"]):
            out.append({"id": f"{name.lower()}_{i}", "lines": [row[0]], "word": row[3], "register": row[2]})
    for name in ("IDENTITY_PROBES", "IDENTITY_PROBES_AR", "HANDOFF", "HANDOFF_AR"):
        for i, lines in enumerate(getattr(A, name)["holdout"]):
            out.append({"id": f"{name.lower()}_{i}", "lines": list(lines)})
    for s in out:
        s["lang"] = detect_language(s["lines"][0])
        s["female"] = s["lang"] == "ar" and any(w in " ".join(s["lines"]) for w in FEMALE_AR)
    return out


_AR_CLITIC = __import__("re").compile(r"^(?:وال|بال|فال|كال|لل|ال|و|ب|ل)(?=[ء-ي]{2})")


def has_word(word: str, text: str | None) -> bool:
    """The dialect word (one or more words) appears in the text, ignoring case, accents and Arabic spelling."""
    if not text or not word:
        return False
    w, t = _words(word), _words(text)
    # Arabic writes 'the', 'and', 'with', 'for' joined to the word: الوظيفة, والفلوس, بالفلوس.
    t = [_AR_CLITIC.sub("", x) if x not in w else x for x in t]
    return any(t[i:i + len(w)] == w for i in range(len(t) - len(w) + 1))


def share(xs: list[bool]) -> float | None:
    return round(sum(xs) / len(xs), 3) if xs else None


def same_outcome(typed: list[tuple[str, str]], heard: list[tuple[str, str]]) -> bool:
    return typed == heard


def referee_wer(ref: str, heard_by: dict[str, str]) -> float | None:
    scores = [wer(ref, h) for h in heard_by.values() if h is not None]
    return min(scores) if scores else None


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))], 3)


def decide(tts_scores: dict, ties: float = 0.02) -> str:
    """Frozen rule: between the ElevenLabs voices, lower worst-case reply error wins; within `ties`, lower median latency."""
    el = {k: v for k, v in tts_scores.items() if k.startswith("eleven")}
    worst = {k: max(v["reply_wer_max"].values()) for k, v in el.items()}
    best = min(worst.values())
    close = [k for k in el if worst[k] - best <= ties]
    return min(close, key=lambda k: el[k]["latency_s"]["p50"])


# ---------- agent runs (offline) ----------
def run_agent(lines: list[str], tmp: str) -> tuple[list[tuple[str, str]], list[dict]]:
    """(action, reply text) per turn, and per turn the spoken reply text and the session's style."""
    from bcc.agent.service import ROOT as AROOT, ApplicantAgent, CaseDirectory
    agent = ApplicantAgent(CaseDirectory.synthetic(AROOT / "data/cases"), Path(tmp) / "audit.jsonl")
    s = agent.start()
    out, replies = [], []
    for line in lines:
        r = agent.turn(s, line)
        out.append((r.action, r.text))
        replies.append({"text": spoken(r.text), "style": s.style})
    return out, replies


# ---------- network ----------
class Timed:
    def __init__(self, client: OpenRouterClient):
        self.c, self.lat = client, {}

    def _t(self, model, fn):
        t0 = time.perf_counter()
        out = fn()
        self.lat.setdefault(model, []).append(time.perf_counter() - t0)
        return out

    def speech(self, model, text, **kw):
        key = hashlib.sha256(json.dumps([model, text, kw], ensure_ascii=False).encode()).hexdigest()[:24]
        f = CACHE / f"{key}.{kw.get('fmt', 'mp3')}"
        if f.exists():
            return f.read_bytes()
        audio = self._t(model, lambda: self.c.speech(model, text, **{k: v for k, v in kw.items() if v is not None})[0])
        f.write_bytes(audio)
        return audio

    def transcribe(self, model, audio, fmt, lang):
        key = hashlib.sha256(model.encode() + audio + (lang or "").encode()).hexdigest()[:24]
        f = CACHE / f"{key}.stt.txt"
        if f.exists():
            return f.read_text(encoding="utf-8")
        try:
            heard = self._t(model, lambda: self.c.transcribe(model, audio, fmt=fmt, language=lang))
        except Exception as e:   # one failed clip is recorded, not fatal
            return f"__error__ {str(e)[:120]}"
        f.write_text(heard, encoding="utf-8")
        return heard


def usage(client) -> float:
    time.sleep(6)   # the account total lags a few seconds behind the calls
    return client.account_usage()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--report", default="voice_stack_compare", help="report name under reports/")
    ap.add_argument("--auto-first-language", action="store_true",
                    help="no language hint on a caller's first line (a live call cannot know it yet); "
                         "later lines get the script's language")
    args = ap.parse_args(argv)
    th = json.loads((ROOT / "eval/thresholds.json").read_text(encoding="utf-8"))["voice_stack"]
    CACHE.mkdir(parents=True, exist_ok=True)
    client = OpenRouterClient()
    t = Timed(client)
    start = usage(client)
    phases, mark = {}, start

    def phase(name):
        nonlocal mark
        now = usage(client)
        phases[name] = round(now - mark, 4)
        mark = now
        if now - start > th["budget_usd"]:
            raise SystemExit(f"budget ${th['budget_usd']} passed after {name}: ${now - start:.2f}")

    scripts = holdout_scripts()
    with tempfile.TemporaryDirectory() as tmp:
        for s in scripts:
            s["typed"], s["replies"] = run_agent(s["lines"], tmp)
            s["region"] = _region(s["replies"][0]["style"])
    pool = ThreadPoolExecutor(args.workers)

    # 1. caller audio from every voice, then every STT on all of it
    caller = {}
    for name, st in TTS.items():
        jobs = [(s, i, line) for s in scripts for i, line in enumerate(s["lines"])]
        audios = list(pool.map(lambda j: t.speech(st.tts_model, j[2], **caller_speech_args(
            st, j[0]["region"], j[0]["lang"], female=j[0]["female"])), jobs))
        for (s, i, _), a in zip(jobs, audios):
            caller[(name, s["id"], i)] = a
        phase(f"tts:{name}:caller")
    # 2. agent replies from every voice
    uniq = {}
    for s in scripts:
        for r in s["replies"]:
            uniq.setdefault(r["text"], r["style"])
    reply_audio = {}
    for name, st in TTS.items():
        items = list(uniq.items())
        audios = list(pool.map(lambda kv: (lambda p: t.speech(p.model, kv[0], voice=p.voice, fmt=p.fmt,
                                                                instructions=p.instructions))(
            profile_for(kv[1], st)), items))
        for (text, _), a in zip(items, audios):
            reply_audio[(name, text)] = a
        phase(f"tts:{name}:replies")
    # 3. transcription: callers by each STT, replies by each referee
    heard = {}
    for m in dict.fromkeys(STT + REFEREES):
        jobs = []
        if m in STT:
            jobs += [("caller", k, a, TTS[k[0]].fmt,
                      None if args.auto_first_language and k[2] == 0
                      else next(s["lang"] for s in scripts if s["id"] == k[1]))
                     for k, a in caller.items()]
        if m in REFEREES:
            jobs += [("reply", k, a, TTS[k[0]].fmt, uniq[k[1]].lang) for k, a in reply_audio.items()]
        outs = list(pool.map(lambda j: t.transcribe(m, j[2], j[3], j[4]), jobs))
        for j, h in zip(jobs, outs):
            heard[(m, j[0], j[1])] = h
        phase(f"stt:{m}")
    pool.shutdown()

    # ---------- scoring (offline) ----------
    rows, agree, dia, dia_miss = [], {}, {}, []
    with tempfile.TemporaryDirectory() as tmp:
        for s in scripts:
            for tts in TTS:
                for stt in STT:
                    lines = [heard[(stt, "caller", (tts, s["id"], i))] for i in range(len(s["lines"]))]
                    got, got_replies = run_agent(lines, tmp)
                    ok = same_outcome(s["typed"], got)
                    if s.get("word"):
                        typed_style, style = s["replies"][0]["style"], got_replies[0]["style"]
                        heard_ok = has_word(s["word"], lines[0])
                        if not heard_ok:
                            dia_miss.append({"stt": stt, "tts": tts, "word": s["word"], "heard": lines[0]})
                        mirrored = (style.lang == typed_style.lang and style.register == typed_style.register
                                    and has_word(s["word"], got[0][1]))
                        for k in (stt, f"{stt}|{tts}", f"{stt}|{s['lang']}"):
                            dia.setdefault(k, {"heard": [], "mirrored": []})
                            dia[k]["heard"].append(heard_ok)
                            dia[k]["mirrored"].append(mirrored)
                    agree.setdefault(stt, []).append(ok)
                    agree.setdefault(f"{stt}|{tts}", []).append(ok)
                    agree.setdefault(f"{stt}|{s['lang']}", []).append(ok)
                    rows.append({"script": s["id"], "lang": s["lang"], "tts": tts, "stt": stt, "agree": ok,
                                 "lines": s["lines"], "heard": lines,
                                 "caller_wer": [wer(a, b) for a, b in zip(s["lines"], lines)],
                                 **({} if ok else {"typed_actions": [a for a, _ in s["typed"]],
                                                   "heard_actions": [a for a, _ in got]})})
    stt_scores = {m: {"spoken_agreement": round(sum(agree[m]) / len(agree[m]), 3),
                      "by_voice": {k: round(sum(agree[f"{m}|{k}"]) / len(agree[f"{m}|{k}"]), 3) for k in TTS},
                      "by_lang": {L: round(sum(agree[f"{m}|{L}"]) / len(agree[f"{m}|{L}"]), 3)
                                  for L in ("en", "es", "ar")},
                      "dialect_word_heard": share(dia[m]["heard"]),
                      "dialect_mirrored": share(dia[m]["mirrored"]),
                      "dialect_by_lang": {L: {"heard": share(dia[f"{m}|{L}"]["heard"]),
                                              "mirrored": share(dia[f"{m}|{L}"]["mirrored"])}
                                          for L in ("en", "es", "ar") if f"{m}|{L}" in dia},
                      "dialect_by_voice": {k: {"heard": share(dia[f"{m}|{k}"]["heard"]),
                                               "mirrored": share(dia[f"{m}|{k}"]["mirrored"])} for k in TTS},
                      "caller_wer_mean": round(statistics.mean(w for r in rows if r["stt"] == m
                                                               for w in r["caller_wer"]), 3),
                      "latency_s": {"p50": pct(t.lat.get(m, []), .5), "p95": pct(t.lat.get(m, []), .95),
                                    "n": len(t.lat.get(m, []))}} for m in STT}
    fid = []
    for (tts, text), _ in reply_audio.items():
        by = {r: heard[(r, "reply", (tts, text))] for r in REFEREES}
        by = {k: (None if v.startswith("__error__") else v) for k, v in by.items()}
        fid.append({"tts": tts, "lang": uniq[text].lang, "text": text, "heard": by, "wer": referee_wer(text, by)})
    words = {s["word"] for s in scripts if s.get("word")}
    spoken_words = {}   # per voice: for each reply containing a caller's dialect word, did a referee hear it
    for f in fid:
        for w in words:
            if has_word(w, f["text"]):
                spoken_words.setdefault(f["tts"], []).append(
                    {"word": w, "lang": f["lang"], "heard": any(has_word(w, h) for h in f["heard"].values())})
    tts_scores = {}
    for name, st in TTS.items():
        fr = [f for f in fid if f["tts"] == name and f["wer"] is not None]
        tts_scores[name] = {
            "model": st.tts_model, "accent_steered": st.steered,
            "reply_wer_max": {L: max((f["wer"] for f in fr if f["lang"] == L), default=None) for L in ("en", "es", "ar")},
            "reply_wer_mean": {L: round(statistics.mean([f["wer"] for f in fr if f["lang"] == L] or [0]), 3)
                               for L in ("en", "es", "ar")},
            "dialect_word_spoken": share([x["heard"] for x in spoken_words.get(name, [])]),
            "dialect_words_missed": sorted({x["word"] for x in spoken_words.get(name, []) if not x["heard"]}),
            "clips": len(fr), "latency_s": {"p50": pct(t.lat.get(st.tts_model, []), .5),
                                            "p95": pct(t.lat.get(st.tts_model, []), .95),
                                            "n": len(t.lat.get(st.tts_model, []))},
            "chars": sum(len(x) for x in uniq) + sum(len(l) for s in scripts for l in s["lines"])}
    prev_path = ROOT / "reports/voice_stack_compare.json"
    prev = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.exists() else {}
    for group, scores in (("stt", stt_scores), ("tts", tts_scores)):
        for k, v in scores.items():   # a cached rerun makes no calls, so it cannot measure latency
            if not v["latency_s"]["n"] and k in prev.get(group, {}):
                v["latency_s"] = prev[group][k]["latency_s"]
    chosen = decide(tts_scores)
    passes = {
        "stt": {m: v["spoken_agreement"] >= th["spoken_agreement_min"] for m, v in stt_scores.items()},
        "tts": {k: all(w is not None and w <= th["reply_wer_max"] for w in v["reply_wer_max"].values())
                for k, v in tts_scores.items()},
        "dialect_stt": {m: v["dialect_word_heard"] >= th["dialect_word_heard_min"]
                        and v["dialect_mirrored"] >= th["dialect_mirrored_min"] for m, v in stt_scores.items()},
        "dialect_tts": {k: (v["dialect_word_spoken"] or 0) >= th["dialect_word_spoken_min"]
                        for k, v in tts_scores.items()}}
    spent = {"total": round(mark - start, 4), "by_phase": phases}
    same = ROOT / f"reports/{args.report}.json"
    same_prev = json.loads(same.read_text(encoding="utf-8")) if same.exists() else {}
    if spent["total"] < 0.01 and same_prev.get("spent_usd"):   # a cached rescore keeps this report's spend
        spent = {**same_prev["spent_usd"], "rescored_from_cache": True}
    report = {"note": __doc__.strip().splitlines()[0], "thresholds": th,
              "corpus": {"scripts": len(scripts), "caller_lines": sum(len(s["lines"]) for s in scripts),
                         "distinct_replies": len(uniq),
                         "by_lang": {L: sum(s["lang"] == L for s in scripts) for L in ("en", "es", "ar")}},
              "stt": stt_scores, "tts": tts_scores, "passes": passes, "chosen_elevenlabs_voice": chosen,
              "spent_usd": spent,
              "dialect_misses": dia_miss,
              "disagreements": [r for r in rows if not r["agree"]], "fidelity": fid}
    report["harness"] = {"auto_first_language": args.auto_first_language}
    (ROOT / f"reports/{args.report}.json").write_text(json.dumps(report, indent=1, ensure_ascii=False),
                                                           encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("corpus", "stt", "tts", "passes", "chosen_elevenlabs_voice",
                                             "spent_usd")}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
