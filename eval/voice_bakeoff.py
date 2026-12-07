"""Which TTS setup actually sounds like each region? Measured, not assumed.

For every candidate and region, the candidate speaks a sentence with NO regional
words and no tú/usted/vos verb forms, so the only cue left is the accent. A panel of
blind audio judges picks the accent from a fixed list. A judge from the same
vendor as the candidate is left out of that candidate's vote, so no model grades
its own family. The panel's majority label is the verdict.

Caveat: no recordings of real regional speakers were used to calibrate the
judges (that would need a licensed download), so how reliable the judges are is
itself Unknown; agreement between independent judges is the evidence.
Whisper transcribes every clip; word error rate shows whether it is intelligible.

The DEV sentence chooses the winner; the HOLDOUT sentence is scored after the choice.
Usage: python -m eval.voice_bakeoff [--out-dir DIR]   (needs OPENROUTER_API_KEY)

Arabic (--lang ar): every Arabic reply is Egyptian colloquial, so there is one target,
"egyptian". Judges pick from egyptian / msa / levantine / gulf / maghrebi; the frozen
bar (eval/thresholds.json voice_ar.egyptian_judged_share) is the share of clips whose
independent-judge majority says egyptian. Results: reports/voice_bakeoff_ar.json.
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bcc.openrouter import OpenRouterClient
from bcc.voice import ACCENT_EGYPT, ACCENTS, TONE, wer

ROOT = Path(__file__).resolve().parents[1]
REGIONS = ["rioplatense", "mexico", "caribe", "chile", "centroamerica", "neutral"]
LABELS = REGIONS + ["castilian"]
LABELS_AR = ["egyptian", "msa", "levantine", "gulf", "maghrebi"]
ALIASES = {"modern standard": "msa", "fusha": "msa", "fus-ha": "msa", "standard arabic": "msa",
           "masri": "egyptian", "cairene": "egyptian", "khaleeji": "gulf", "darija": "maghrebi"}

SENTENCES = {
    "dev": "La entrevista quedó programada para el martes a las diez de la mañana. Antes de esa fecha, "
           "conviene reunir los comprobantes de ingresos de los últimos treinta días.",
    "holdout": "Si la familia tiene muy poco dinero este mes, la solicitud puede recibir un trámite más "
               "rápido. Una persona del equipo revisará los documentos y llamará para confirmar.",
}
# Egyptian colloquial sentences in the agent's own register. The dialect is in the words too
# (عايز, دلوقتي, إزاي), so the judges hear Masri text; the question is whether the voice sounds
# Cairene or reads it in a Gulf, Levantine or formal accent.
SENTENCES_AR = {
    "dev": "حضرتك ممكن تقدم دلوقتي من البيت، والمقابلة هتكون يوم التلات الساعة تسعة الصبح. "
           "ياريت تجهز ورق المرتب بتاع آخر تلاتين يوم.",
    "holdout": "لو الفلوس قليلة الشهر ده، الطلب ممكن يتراجع بسرعة. حد من الموظفين هيبص على الورق "
               "ويكلم حضرتك عشان يأكد الميعاد.",
}
ELEVEN_TAG = {"rioplatense": "Argentine", "mexico": "Mexican", "caribe": "Puerto Rican", "chile": "Chilean",
              "centroamerica": "Salvadoran", "neutral": "neutral Latin American"}

CANDIDATES_AR = {
    "gemini-3.8-flash-tts": {"model": "google/gemini-3.8-flash-tts", "voice": "Charon", "fmt": "wav",
                             "steer": "instructions"},
    "gemini-2.5-pro-tts": {"model": "google/gemini-2.5-pro-tts", "voice": "Charon", "fmt": "wav",
                           "steer": "instructions"},
    "eleven-v3+tag": {"model": "elevenlabs/eleven-v3", "voice": "sarah", "fmt": "mp3", "steer": "tag"},
    # Negative controls: the same Masri sentence, voice told to use another accent. If the judges
    # still say "egyptian" here, they are reading the words, not hearing the accent.
    "control-gulf": {"model": "google/gemini-3.8-flash-tts", "voice": "Charon", "fmt": "wav", "steer": "instructions",
                     "expect": "gulf", "accent": "Speak Arabic as a native speaker from Riyadh, Saudi Arabia, with a "
                                                 "natural Gulf (Najdi) accent and Gulf intonation."},
    "control-levantine": {"model": "google/gemini-3.8-flash-tts", "voice": "Charon", "fmt": "wav",
                          "steer": "instructions", "expect": "levantine",
                          "accent": "Speak Arabic as a native speaker from Damascus, Syria, with a natural Levantine "
                                    "accent: qaf as a glottal stop, jim as a soft 'zh', Levantine intonation."},
}
CANDIDATES = {
    "gemini-3.8-flash-tts": {"model": "google/gemini-3.8-flash-tts", "voice": "Kore", "fmt": "wav", "steer": "instructions"},
    "gemini-2.5-pro-tts": {"model": "google/gemini-2.5-pro-tts", "voice": "Kore", "fmt": "wav", "steer": "instructions"},
    "eleven-v3+tag": {"model": "elevenlabs/eleven-v3", "voice": "sarah", "fmt": "mp3", "steer": "tag"},
    "eleven-v3 (no steer)": {"model": "elevenlabs/eleven-v3", "voice": "sarah", "fmt": "mp3", "steer": None},
}
JUDGES = {"gpt-audio": "openai/gpt-audio", "qwen-omni": "qwen/qwen3.8-omni-flash",
          "mimo": "xiaomi/mimo-v2.6-pro", "muse": "meta/muse-wonder", "gemini": "google/gemini-4-carbon"}


def vendor(model: str) -> str:
    return model.split("/")[0]
PROMPT = ("You will hear one short clip of Spanish speech. Ignore the words; judge only the speaker's "
          "accent. Which accent is it? Answer with exactly one word from this list: " + ", ".join(LABELS) + ".")
PROMPT_AR = ("You will hear one short clip of Arabic speech. Judge the speaker's pronunciation and accent "
             "(how jim and qaf are said, intonation), not only the vocabulary. Which variety does the speaker "
             "sound like? Answer with exactly one word from this list: " + ", ".join(LABELS_AR) + ".")
STT = "openai/whisper-large-v3"


def parse_label(answer: str, labels: list[str] = LABELS) -> str:
    low = answer.lower()
    for alias, label in ALIASES.items():
        if label in labels:
            low = low.replace(alias, label)
    found = [l for l in labels if l in low]
    return found[0] if len(found) == 1 else ("unclear:" + low[:40])


def synth(client, cand: dict, region: str, text: str) -> bytes:
    if cand["steer"] == "instructions":
        instr = f"Speak Spanish as {ACCENTS[region]}. {TONE['usted']}"
        audio, _ = client.speech(cand["model"], text, voice=cand["voice"], fmt=cand["fmt"], instructions=instr)
    elif cand["steer"] == "tag":
        audio, _ = client.speech(cand["model"], f"[{ELEVEN_TAG[region]} accent] {text}",
                                 voice=cand["voice"], fmt=cand["fmt"])
    else:
        audio, _ = client.speech(cand["model"], text, voice=cand["voice"], fmt=cand["fmt"])
    return audio


def synth_ar(client, cand: dict, text: str) -> bytes:
    if cand["steer"] == "instructions":
        audio, _ = client.speech(cand["model"], text, voice=cand["voice"], fmt=cand["fmt"],
                                 instructions=f"{cand.get('accent', ACCENT_EGYPT)} {TONE['usted']}")
    else:
        audio, _ = client.speech(cand["model"], f"[Egyptian accent] {text}", voice=cand["voice"], fmt=cand["fmt"])
    return audio


def run_one_ar(client, out_dir: Path, split: str, name: str) -> dict:
    cand, text = CANDIDATES_AR[name], SENTENCES_AR[split]
    row = {"split": split, "candidate": name, "region": cand.get("expect", "egyptian")}
    path = out_dir / f"ar_{split}_{name}.{cand['fmt']}"
    try:
        audio = path.read_bytes() if path.exists() else synth_ar(client, cand, text)
        path.write_bytes(audio)
        row["clip"] = path.name
        labels = {}
        for j, model in JUDGES.items():
            try:
                labels[j] = parse_label(client.ask_about_audio(model, PROMPT_AR, audio, fmt=cand["fmt"]), LABELS_AR)
            except Exception as e:  # a judge that cannot take this clip abstains
                labels[j] = "unclear:error " + str(e)[:60]
        row["labels"], row["verdict"] = labels, verdict(labels, cand["model"])
        heard = client.transcribe(STT, audio, fmt=cand["fmt"], language="ar")
        row["wer"], row["heard"] = wer(text, heard), heard
    except Exception as e:  # one failed clip is recorded, not fatal
        row["error"] = str(e)[:200]
    return row


def score_ar(rows: list[dict], split: str) -> dict:
    out = {}
    for name in CANDIDATES_AR:
        rs = [r for r in rows if r["split"] == split and r["candidate"] == name and "error" not in r]
        out[name] = {"n": len(rs)} if not rs else {
            "n": len(rs), "egyptian_judged_share": round(sum(r["verdict"] == "egyptian" for r in rs) / len(rs), 3),
            "intended": rs[0]["region"],
            "labels": [r["labels"] for r in rs], "mean_wer": round(sum(r["wer"] for r in rs) / len(rs), 3)}
    return out


def verdict(labels: dict, cand_model: str) -> str:
    votes = [l for j, l in labels.items()
             if vendor(JUDGES[j]) != vendor(cand_model) and not l.startswith("unclear")]
    if not votes:
        return "no_vote"
    top = max(sorted(set(votes)), key=votes.count)
    return top if votes.count(top) > len(votes) / 2 else "no_majority"


def judge_clip(client, row: dict, audio: bytes, fmt: str) -> None:
    labels = {}
    for j, model in JUDGES.items():
        try:
            labels[j] = parse_label(client.ask_about_audio(model, PROMPT, audio, fmt=fmt))
        except Exception as e:  # a judge that cannot take this clip abstains
            labels[j] = "unclear:error " + str(e)[:60]
    row["labels"] = labels
    row["verdict"] = verdict(labels, CANDIDATES[row["candidate"]]["model"])


CLIP_NAMES = {"eleven-v3 (no steer)": "eleven-v3-nosteer"}


def run_one(client, out_dir: Path, split: str, name: str, region: str, rejudge: bool = False) -> dict:
    cand, text = CANDIDATES[name], SENTENCES[split]
    row = {"split": split, "candidate": name, "region": region}
    path = out_dir / f"{split}_{CLIP_NAMES.get(name, name)}_{region}.{cand['fmt']}"
    try:
        if rejudge and path.exists():
            audio = path.read_bytes()
        else:
            audio = synth(client, cand, region, text)
            path.write_bytes(audio)
        row["clip"] = path.name
        judge_clip(client, row, audio, cand["fmt"])
        heard = client.transcribe(STT, audio, fmt=cand["fmt"], language="es")
        row["wer"], row["heard"] = wer(text, heard), heard
    except Exception as e:  # one failed clip is recorded, not fatal
        row["error"] = str(e)[:200]
    return row


def score(rows: list[dict], split: str) -> dict:
    out = {}
    for name in CANDIDATES:
        rs = [r for r in rows if r["split"] == split and r["candidate"] == name and "error" not in r]
        if not rs:
            out[name] = {"n": 0}
            continue
        out[name] = {"n": len(rs),
                     "panel_accuracy": round(sum(r["verdict"] == r["region"] for r in rs) / len(rs), 3),
                     "per_judge_accuracy": {j: round(sum(r["labels"][j] == r["region"] for r in rs) / len(rs), 3)
                                            for j in JUDGES},
                     "correct_regions": [r["region"] for r in rs if r["verdict"] == r["region"]],
                     "mean_wer": round(sum(r["wer"] for r in rs) / len(rs), 3)}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(ROOT / ".cache/voice_bakeoff"))
    ap.add_argument("--splits", nargs="*", default=["dev", "holdout"])
    ap.add_argument("--candidates", nargs="*", default=None)
    ap.add_argument("--rejudge", action="store_true", help="reuse saved clips; rerun only judges and STT")
    ap.add_argument("--lang", choices=["es", "ar"], default="es")
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    client = OpenRouterClient()
    before = client.account_usage()
    if args.lang == "ar":
        names = [n for n in (args.candidates or CANDIDATES_AR) if n in CANDIDATES_AR]
        jobs = [(s, n) for s in args.splits for n in names]
        with ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(pool.map(lambda j: run_one_ar(client, out_dir, *j), jobs))
        report = {"judges": JUDGES, "stt": STT, "sentences": SENTENCES_AR, "labels": LABELS_AR,
                  "prompt": PROMPT_AR, "scores": {s: score_ar(rows, s) for s in args.splits}, "rows": rows,
                  "spent_usd": round(client.account_usage() - before, 4)}
        (ROOT / "reports/voice_bakeoff_ar.json").write_text(json.dumps(report, indent=1, ensure_ascii=False),
                                                            encoding="utf-8")
        print(json.dumps({s: {n: {k: v for k, v in d.items() if k != "labels"} for n, d in sc.items()}
                          for s, sc in report["scores"].items()}, indent=1))
        print("errors:", [r for r in rows if "error" in r][:5])
        print("spent $", report["spent_usd"])
        return 0
    jobs = [(s, n, r) for s in args.splits for n in (args.candidates or CANDIDATES) for r in REGIONS]
    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(lambda j: run_one(client, out_dir, *j, rejudge=args.rejudge), jobs))
    report = {"judges": JUDGES, "stt": STT, "sentences": SENTENCES, "labels": LABELS,
              "scores": {s: score(rows, s) for s in args.splits}, "rows": rows,
              "spent_usd": round(client.account_usage() - before, 4)}
    (ROOT / "reports/voice_bakeoff.json").write_text(json.dumps(report, indent=1, ensure_ascii=False),
                                                       encoding="utf-8")
    print(json.dumps(report["scores"], indent=1))
    print("errors:", [r for r in rows if "error" in r][:5])
    print("spent $", report["spent_usd"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
