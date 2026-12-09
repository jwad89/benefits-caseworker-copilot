"""Spoken demo: caller speaks -> speech-to-text -> agent -> reply spoken in the caller's dialect.

    python -m bcc.voice_demo            # needs OPENROUTER_API_KEY; writes docs/demo/
    python -m bcc.voice_demo --only eg eg2   # re-record only these calls, keep the rest
    python -m bcc.voice_demo --stack gemini-whisper   # the earlier Gemini + Whisper set-up

Every step is real except the caller: the caller's lines are synthetic speech
(a TTS voice told to use that region's accent) reading scripted synthetic text.
The agent hears only what speech-to-text heard, never the script, so a
mishearing shows up in the transcript and in what the agent does next.
Writes MP3s, transcript.json and a static index.html (no scripts).
"""
from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .agent.adapter import MockElevenLabsAdapter
from .agent.dialect import Style
from .agent.service import ROOT, ApplicantAgent, CaseDirectory
from .elevenlabs import child_env
from .openrouter import OpenRouterClient
from .voice import DEFAULT_STACK, STACKS, caller_instructions, caller_speech_args, profile_for, speak, wer

OUT = ROOT / "docs/demo"
CITATION = re.compile(r"\s*\((?:7 CFR|VA SNAP)(?:[^()]|\([^()]*\))*\)")   # allows '273.2(e)(3)' inside
DAYS = {"Mon": "Monday", "Tue": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday", "Fri": "Friday"}
MONTHS = {"Jan": "January", "Feb": "February", "Mar": "March", "Apr": "April", "Jun": "June", "Jul": "July",
          "Aug": "August", "Sep": "September", "Oct": "October", "Nov": "November", "Dec": "December"}
EN_SLOT = re.compile(r"\b(Mon|Tue|Wed|Thu|Fri) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (\d{1,2}), "
                     r"(\d{1,2}):(\d{2}) (AM|PM)")
MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر",
             "نوفمبر", "ديسمبر"]
MONTHS_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
             "octubre", "noviembre", "diciembre"]

SCRIPTS = [
    {"id": "en", "title": "English: identity check before any case details, then booking",
     "caller_region": "en", "lines": ["What's the status of case C one zero zero two?", "CODE",
                                      "Can I book my interview?", "The first one, please."]},
    {"id": "es", "title": "Spanish (usted): identity check and booking, with times said in Spanish",
     "caller_region": "neutral", "case": "C-1004",
     "lines": ["Buenas tardes. ¿Me puede decir cómo va mi caso C-1004?", "CODE",
               "Quiero agendar mi entrevista, por favor.", "La primera, por favor."]},
    {"id": "mx", "title": "Mexican Spanish (tú): the caller's own words, 'chamba' and 'lana'",
     "caller_region": "mexico", "lines": ["No tengo chamba y no me alcanza la lana, ¿cómo aplico?"]},
    {"id": "rio", "title": "Rioplatense Spanish (vos), then asks for a person",
     "caller_region": "rioplatense", "lines": ["Che, ¿vos me podés ayudar a solicitar? No tengo laburo.",
                                               "Quiero hablar con una persona."]},
    # The caller is a woman (feminine عايزة); the assistant's voice is male because it calls itself مساعد.
    {"id": "eg", "title": "Egyptian Arabic: identity check and booking, with the time said the Egyptian way",
     "caller_region": "egypt", "lang": "ar", "case": "C-1004", "caller_female": True,
     "lines": ["مساء الخير، لو سمحت عايزة أعرف أخبار القضية بتاعتي C-1004", "CODE",
               "عايزة أحجز ميعاد المقابلة", "الأول لو سمحت"]},
    {"id": "eg2", "title": "Egyptian Arabic: no work and not enough money, so the answer explains expedited service",
     "caller_region": "egypt", "lang": "ar", "caller_female": True,
     "lines": ["عايزة أقدم على سناب. مفيش شغلانة والفلوس مش مكفية خالص."]},
]


def _say_slot(m: re.Match) -> str:
    day, month, dom, hh, mm, half = m.groups()
    time = hh if mm == "00" else f"{hh}:{mm}"
    return f"{DAYS[day]}, {MONTHS.get(month, month)} {dom}, {time} {'a.m.' if half == 'AM' else 'p.m.'}"


def spoken(text: str) -> str:
    """What the voice says: the reply without bracketed rule citations (the transcript keeps them),
    with abbreviated English slot times written out so the voice reads them naturally."""
    text = EN_SLOT.sub(_say_slot, CITATION.sub("", text)).replace("m..", "m.")
    return re.sub(r"\s+", " ", text).strip()


def spanish_date(mdy: str) -> str:
    m, d, y = (int(x) for x in mdy.split("/"))
    return f"{d} de {MONTHS_ES[m - 1]} de {y}"


def arabic_date(mdy: str) -> str:
    """'07/15/1986' -> '15 يوليو 1986', as an Egyptian caller says a birth date."""
    m, d, y = (int(x) for x in mdy.split("/"))
    return f"{d} {MONTHS_AR[m - 1]} {y}"


def english_date(mdy: str) -> str:
    """How a caller says a birth date aloud: '07/15/1986' -> 'July 15, 1986' (TTS misreads the digits)."""
    import calendar
    m, d, y = (int(x) for x in mdy.split("/"))
    return f"{calendar.month_name[m]} {d}, {y}"


__all__ = ["caller_instructions", "run", "render", "spoken"]


def to_mp3(wav: bytes, path: Path) -> None:
    """Mono 64 kbit/s MP3 for the page. Takes WAV (Gemini) or MP3 (ElevenLabs); ffmpeg reads either."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        path.with_suffix(".wav").write_bytes(wav)
        return
    with tempfile.NamedTemporaryFile(suffix=".wav" if wav[:4] == b"RIFF" else ".mp3", delete=False) as f:
        f.write(wav)
    try:
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", f.name, "-ac", "1", "-b:a", "64k", str(path)],
                       check=True, env=child_env())   # ffmpeg does not get the API keys
    finally:
        Path(f.name).unlink(missing_ok=True)


def run(client: OpenRouterClient, out: Path = OUT, only: list[str] | None = None,
        stack: str = DEFAULT_STACK) -> dict:
    st = STACKS[stack]
    audio_dir = out / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    cases = ROOT / "data/cases"
    if not any(cases.glob("C-*/application.json")):
        from .docs.synth import make_corpus
        make_corpus(cases)
    record = {"stack": st.name, "tts_model": st.tts_model, "stt_model": st.stt_model,
              "accent_steered": st.steered, "conversations": []}
    kept = {}
    if only:   # keep the recorded calls that are not being re-recorded
        old = json.loads((out / "transcript.json").read_text(encoding="utf-8"))
        kept = {c["id"]: c for c in old["conversations"] if c["id"] not in only}
    with tempfile.TemporaryDirectory() as tmp:
        agent = ApplicantAgent(CaseDirectory.synthetic(cases), Path(tmp) / "audit.jsonl")
        adapter = MockElevenLabsAdapter(agent)
        for script in SCRIPTS:
            if script["id"] in kept:
                record["conversations"].append(kept[script["id"]])
                continue
            if only and script["id"] not in only:
                continue
            conv = adapter.start_conversation()
            case = agent.cases.get(script.get("case", "C-1002"))
            lang = script.get("lang") or ("en" if script["caller_region"] == "en" else "es")
            turns = []
            queue, retried, stopped = list(script["lines"]), False, None
            n = 0
            while queue:
                line = queue.pop(0)
                n += 1
                is_code = line == "CODE"
                if is_code:   # the caller reads back the code that was 'texted' (mock) and their birth date
                    if not agent.outbox:   # the agent never asked for a code: the call failed, say so
                        stopped = "the agent did not send a verification code, so the call stopped here"
                        print(f"[{script['id']}] no code was sent; stopping this call", flush=True)
                        break
                    code = agent.outbox[-1]["code"]
                    line = {"en": f"The code is {code}, and I was born on {english_date(case['dob'])}.",
                            "ar": f"الكود {code}، وتاريخ ميلادي {arabic_date(case['dob'])}."}.get(
                        lang, f"El código es {code} y nací el {spanish_date(case['dob'])}.")
                caller_wav, _ = client.speech(st.tts_model, line, **caller_speech_args(
                    st, script["caller_region"], lang, female=script.get("caller_female", False)))
                heard = client.transcribe(st.stt_model, caller_wav, fmt=st.fmt, language=lang)
                result = adapter.user_message(conv, heard)
                style = adapter.sessions[conv].style or Style("en", "neutral", None, {})
                profile = profile_for(style, st)
                reply = result["agent_response"]
                reply_wav = speak(client, spoken(reply), profile)
                # Fidelity: does the voice say exactly the reply text? Speech models can add or drop words.
                reply_heard = client.transcribe(st.stt_model, reply_wav, fmt=st.fmt, language=style.lang)
                stem = f"{script['id']}_{n}"
                to_mp3(caller_wav, audio_dir / f"{stem}_caller.mp3")
                to_mp3(reply_wav, audio_dir / f"{stem}_agent.mp3")
                turns.append({"script": line, "heard": heard, "reply": reply, "spoken_reply": spoken(reply),
                              "reply_heard": reply_heard, "reply_wer": wer(spoken(reply), reply_heard),
                              "action": result.get("action"), "tools": [c["name"] for c in result["tool_calls"]],
                              "voice_region": profile.region, "register": style.register,
                              "caller_audio": f"audio/{stem}_caller.mp3", "agent_audio": f"audio/{stem}_agent.mp3"})
                print(f"[{script['id']}] heard: {heard!r} -> {result.get('action')} ({profile.region})", flush=True)
                if is_code and result.get("action") == "identity_failed" and not retried:
                    queue.insert(0, "CODE")   # a real caller repeats the code once when it was misheard
                    retried = True
            record["conversations"].append({"id": script["id"], "title": script["title"], "lang": lang,
                                            "caller_region": script["caller_region"], "turns": turns,
                                            **({"stopped": stopped} if stopped else {})})
    record["exact_transcripts"] = sum(_same(t["script"], t["heard"]) for c in record["conversations"]
                                      for t in c["turns"])
    record["turns"] = sum(len(c["turns"]) for c in record["conversations"])
    record["reply_wer_max"] = max(t["reply_wer"] for c in record["conversations"] for t in c["turns"])
    (out / "transcript.json").write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "index.html").write_text(render(record), encoding="utf-8")
    return record


def _same(a: str, b: str) -> bool:
    norm = lambda s: re.sub(r"[^\w]", "", s.lower())
    return norm(a) == norm(b)


CSS = """
:root{--bg:#fff;--fg:#1d1d1f;--mute:#5f6368;--line:#e3e3e6;--card:#f7f7f8;--accent:#257de0;--agent:#eef5fd}
@media (prefers-color-scheme:dark){:root{--bg:#121214;--fg:#ececef;--mute:#a0a0a8;--line:#2c2c31;--card:#1b1b1f;--accent:#338ced;--agent:#16263a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:860px;margin:0 auto;padding:40px 20px 80px}h1{font-size:30px;line-height:1.2;margin:0 0 8px}
.lede{color:var(--mute);margin:0 0 28px;max-width:680px}h2{font-size:19px;margin:40px 0 12px}
.turn{border:1px solid var(--line);border-radius:12px;margin:12px 0;overflow:hidden}
.row{padding:14px 16px;display:grid;gap:6px}.row.agent{background:var(--agent);border-top:1px solid var(--line)}
.who{font-size:12px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;color:var(--mute)}
.heard{font-size:13px;color:var(--mute)}audio{width:100%;height:36px}
.tag{display:inline-block;font-size:12px;border:1px solid var(--line);border-radius:999px;padding:1px 8px;margin-right:6px;color:var(--mute)}
.note{background:var(--card);border-radius:12px;padding:14px 16px;color:var(--mute);font-size:14px;margin-top:36px}
.reply{white-space:pre-line}
"""


def render(record: dict) -> str:
    e = html.escape
    parts = ["<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
             "<meta name='viewport' content='width=device-width,initial-scale=1'>",
             "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'; media-src 'self'\">",
             "<title>Benefits caseworker copilot: spoken demo</title><style>", CSS, "</style></head><body><main>",
             "<h1>Hear it answer in the caller's own Spanish or Egyptian Arabic</h1>",
             "<p class='lede'>Each caller line below was spoken, transcribed by speech-to-text, and answered by "
             "the assistant from what it heard. The reply uses the caller's own words (tú, usted or vos; "
             "<em>chamba</em>, <em>laburo</em>; in Egyptian Arabic, the polite <span lang='ar'>حضرتك</span>)"
             + (", and the voice is told to use the caller's regional accent. " if record.get("accent_steered", True)
                else ". The voice is a preset ElevenLabs voice: its accent is not set per region. ")
             + "Everything is synthetic: no real people, voices or case data.</p>"]
    for conv in record["conversations"]:
        parts.append(f"<h2>{e(conv['title'])}</h2>")
        # Arabic text runs right to left; the page chrome (labels, tags) stays left to right.
        rtl = " lang='ar' dir='rtl'" if conv.get("lang") == "ar" else ""
        for t in conv["turns"]:
            tags = f"<span class='tag'>voice: {e(t['voice_region'])}</span><span class='tag'>register: {e(t['register'])}</span>"
            tags += "".join(f"<span class='tag'>tool: {e(x)}</span>" for x in t["tools"])
            parts.append(
                "<div class='turn'><div class='row'><span class='who'>Caller</span>"
                f"<audio controls preload='none' src='{e(t['caller_audio'])}'></audio>"
                f"<div class='heard'>Speech-to-text heard: “<span{rtl}>{e(t['heard'])}</span>”</div></div>"
                "<div class='row agent'><span class='who'>Assistant</span>"
                f"<audio controls preload='none' src='{e(t['agent_audio'])}'></audio>"
                f"<div class='reply'{rtl}>{e(t['reply'])}</div><div>{tags}</div></div></div>")
        if conv.get("note"):
            parts.append(f"<p class='note'>{e(conv['note'])}</p>")
        if conv.get("stopped"):
            parts.append(f"<p class='note'>Call stopped: {e(conv['stopped'])}.</p>")
    parts.append(
        f"<p class='note'>Speech: {e(record['tts_model'])}. Speech-to-text: {e(record['stt_model'])}. "
        f"Speech-to-text matched the script word for word on {record['exact_transcripts']} of {record['turns']} "
        "caller lines. How this set-up compares with Gemini speech and Whisper is measured in "
        "reports/voice_stack_compare.json. No native Spanish or Egyptian Arabic speaker has listened yet. "
        "Rule citations are shown in the text and left out of the speech.</p>")
    parts.append("</main></body></html>")
    return "".join(parts)


def rescore(out: Path = OUT) -> dict:
    """Re-score the recorded demo with the current wer() and re-render the page (no network)."""
    record = json.loads((out / "transcript.json").read_text(encoding="utf-8"))
    for t in (t for c in record["conversations"] for t in c["turns"]):
        t["reply_wer"] = wer(t["spoken_reply"], t["reply_heard"])
    record["reply_wer_max"] = max(t["reply_wer"] for c in record["conversations"] for t in c["turns"])
    (out / "transcript.json").write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "index.html").write_text(render(record), encoding="utf-8")
    return record


if __name__ == "__main__":
    if "--rescore" in sys.argv:
        r = rescore()
        sys.exit(print(f"rescored {OUT}; max reply WER {r['reply_wer_max']}"))
    c = OpenRouterClient()
    if not c.available:
        sys.exit("Set OPENROUTER_API_KEY to generate the spoken demo; docs/demo/ already has a recorded copy.")
    before = c.account_usage()
    only = sys.argv[sys.argv.index("--only") + 1:] if "--only" in sys.argv else None
    stack = sys.argv[sys.argv.index("--stack") + 1] if "--stack" in sys.argv else DEFAULT_STACK
    if only:
        only = [x for x in only if not x.startswith("--") and x not in STACKS]
    rec = run(c, only=only, stack=stack)
    print(f"wrote {OUT}; {rec['exact_transcripts']}/{rec['turns']} exact transcripts; "
          f"spent ${c.account_usage() - before:.4f}")
