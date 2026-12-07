"""Does each voice sound like a native speaker, or like a foreigner reading the language?

Owner, 2026-12-07: "If you think accents should be include it then do it." Regional accent
(Rioplatense vs Mexican, Cairene vs Gulf) was tested in eval/voice_bakeoff.py and the judges
failed their controls. The accent risk that matters for the ElevenLabs stack is coarser:
OpenRouter exposes only ElevenLabs' English-trained preset voices, which may sound foreign in
Spanish or Arabic. This check asks one question per clip: native or foreign.

Candidates per language: the Gemini voice as the product used it, eleven-v4 and eleven-v4-turbo
with the product's preset voices, and a CONTROL: the Gemini voice told to speak with a strong
American English accent. If the judges do not call the control foreign, the test is inconclusive
(eval/thresholds.json "voice_native", frozen before this file existed).

Usage: python -m eval.voice_native_check   (needs OPENROUTER_API_KEY; about $1)
Writes reports/voice_native_check.json. Clips are cached in .cache/voice_native/.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bcc.openrouter import OpenRouterClient
from bcc.voice import ACCENT_EGYPT, EXACT, STACKS, TONE
from eval.voice_bakeoff import JUDGES, SENTENCES, SENTENCES_AR, parse_label, verdict

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache/voice_native"
LABELS = ["native", "foreign"]
EL = STACKS["elevenlabs"]
NEUTRAL_ES = ("Speak Spanish as a native Latin American Spanish speaker with a clear, neutral accent. "
              f"{TONE['usted']} {EXACT}")
FOREIGN = {"es": "Speak this Spanish text with a strong American English accent, like a native English speaker "
                 "who learned Spanish as an adult: English vowels, an English 'r', English rhythm.",
           "ar": "Speak this Arabic text with a strong American English accent, like a native English speaker "
                 "who learned Arabic as an adult: no Arabic throat sounds, English vowels and rhythm."}


def candidates(lang: str) -> dict:
    agent = EL.agent_voice_ar if lang == "ar" else EL.agent_voice
    native = f"{ACCENT_EGYPT} {TONE['usted']} {EXACT}" if lang == "ar" else NEUTRAL_ES
    gvoice = "Charon" if lang == "ar" else "Kore"
    return {
        "gemini-3.8-flash-tts": {"model": "google/gemini-3.8-flash-tts", "voice": gvoice, "fmt": "wav",
                                 "instructions": native},
        "eleven-v4": {"model": "elevenlabs/eleven-v4", "voice": agent, "fmt": "mp3"},
        "eleven-v4-turbo": {"model": "elevenlabs/eleven-v4-turbo", "voice": agent, "fmt": "mp3"},
        "control-foreign": {"model": "google/gemini-3.8-flash-tts", "voice": gvoice, "fmt": "wav",
                            "instructions": FOREIGN[lang], "expect": "foreign"},
    }


def prompt(lang: str) -> str:
    name = "Arabic" if lang == "ar" else "Spanish"
    return (f"You will hear one short clip of {name} speech. Ignore the meaning of the words. Judge only the "
            f"pronunciation: does the speaker sound like a native {name} speaker, or like a non-native speaker "
            f"with a foreign accent? Answer with exactly one word: native or foreign.")


def score(rows: list[dict], th: dict) -> dict:
    out = {}
    for lang in ("es", "ar"):
        rs = [r for r in rows if r["lang"] == lang and "error" not in r]
        ctrl = [r for r in rs if r["candidate"] == "control-foreign"]
        ctrl_ok = sum(r["verdict"] == "foreign" for r in ctrl) / len(ctrl) if ctrl else 0.0
        conclusive = ctrl_ok >= th["control_foreign_min"]
        cands = {}
        for name in dict.fromkeys(r["candidate"] for r in rs if r["candidate"] != "control-foreign"):
            mine = [r for r in rs if r["candidate"] == name]
            share = sum(r["verdict"] == "native" for r in mine) / len(mine)
            cands[name] = {"n": len(mine), "native_share": round(share, 3),
                           "verdicts": [r["verdict"] for r in mine],
                           "pass": (share >= th["native_share_min"]) if conclusive else "inconclusive"}
        out[lang] = {"control_judged_foreign": round(ctrl_ok, 3), "conclusive": conclusive, "candidates": cands}
    return out


def run_clip(client, lang: str, split: str, name: str, cand: dict) -> dict:
    text = (SENTENCES_AR if lang == "ar" else SENTENCES)[split]
    row = {"lang": lang, "split": split, "candidate": name}
    path = CACHE / f"{lang}_{split}_{name}.{cand['fmt']}"
    try:
        if path.exists():
            audio = path.read_bytes()
        else:
            kw = {"instructions": cand["instructions"]} if cand.get("instructions") else {}
            audio, _ = client.speech(cand["model"], text, voice=cand["voice"], fmt=cand["fmt"], **kw)
            path.write_bytes(audio)
        labels = {}
        for j, model in JUDGES.items():
            try:
                labels[j] = parse_label(client.ask_about_audio(model, prompt(lang), audio, fmt=cand["fmt"]), LABELS)
            except Exception as e:  # a judge that cannot take this clip abstains
                labels[j] = "unclear:error " + str(e)[:60]
        row["clip"], row["labels"], row["verdict"] = path.name, labels, verdict(labels, cand["model"])
    except Exception as e:  # one failed clip is recorded, not fatal
        row["error"] = str(e)[:200]
    return row


def main() -> int:
    th = json.loads((ROOT / "eval/thresholds.json").read_text(encoding="utf-8"))["voice_native"]
    CACHE.mkdir(parents=True, exist_ok=True)
    client = OpenRouterClient()
    before = client.account_usage()
    jobs = [(lang, split, name, c) for lang in ("es", "ar") for split in ("dev", "holdout")
            for name, c in candidates(lang).items()]
    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(lambda j: run_clip(client, *j), jobs))
    report = {"note": __doc__.strip().splitlines()[0], "thresholds": th, "judges": JUDGES,
              "prompts": {L: prompt(L) for L in ("es", "ar")}, "scores": score(rows, th), "rows": rows,
              "spent_usd": round(client.account_usage() - before, 4)}
    (ROOT / "reports/voice_native_check.json").write_text(json.dumps(report, indent=1, ensure_ascii=False),
                                                          encoding="utf-8")
    print(json.dumps(report["scores"], indent=1), "\nerrors:", [r for r in rows if "error" in r][:4],
          "\nspent $", report["spent_usd"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
