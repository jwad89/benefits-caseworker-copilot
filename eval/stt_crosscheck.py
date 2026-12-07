"""Diagnostic, added after the Egyptian Arabic demo missed the reply word-error bar.

The demo measures what the voice said by transcribing it with Whisper. A high word error
rate can mean the voice said the wrong words or that Whisper misheard Egyptian Arabic.
This script transcribes the same recorded agent replies with two other speech-to-text
models from vendors other than the voice's (Google), so a word all three agree on
reflects the audio. It does not change the frozen score: the demo's Whisper number stands.

Usage: python -m eval.stt_crosscheck [--lang ar]   (needs OPENROUTER_API_KEY)
Writes reports/stt_crosscheck_<lang>.json.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from bcc.openrouter import OpenRouterClient
from bcc.voice import wer

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "docs/demo"
MODELS = ["elevenlabs/scribe-v2", "microsoft/mai-transcribe-2.5"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="ar")
    args = ap.parse_args(argv)
    record = json.loads((DEMO / "transcript.json").read_text(encoding="utf-8"))
    client = OpenRouterClient()
    before = client.account_usage()
    rows = []
    for conv in record["conversations"]:
        if conv.get("lang") != args.lang:
            continue
        for t in conv["turns"]:
            audio = (DEMO / t["agent_audio"]).read_bytes()
            row = {"clip": t["agent_audio"], "approved": t["spoken_reply"],
                   "whisper": {"heard": t["reply_heard"], "wer": t["reply_wer"]}}
            for m in MODELS:
                try:
                    heard = client.transcribe(m, audio, fmt="mp3", language=args.lang)
                    row[m] = {"heard": heard, "wer": wer(t["spoken_reply"], heard)}
                except Exception as e:  # a model that cannot take the clip is recorded, not fatal
                    row[m] = {"error": str(e)[:200]}
            rows.append(row)
    summary = {name: max((r[name]["wer"] for r in rows if "wer" in r.get(name, {})), default=None)
               for name in ["whisper"] + MODELS}
    report = {"note": __doc__.strip().splitlines()[0], "max_wer_by_stt": summary, "rows": rows,
              "spent_usd": round(client.account_usage() - before, 4)}
    (ROOT / f"reports/stt_crosscheck_{args.lang}.json").write_text(
        json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1), "spent $", report["spent_usd"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
