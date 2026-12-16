# Benefits Caseworker Copilot

**High-volume status checks, interview scheduling, and missing-document calls tie up county SNAP caseworkers and leave multilingual families on hold.** This prototype demonstrates routine phone intake in **English, Spanish, and Egyptian Arabic** and pre-checks synthetic pay stubs and leases. Caseworkers retain every eligibility decision ([7 CFR 272.4](https://www.ecfr.gov/current/title-7/section-272.4)).

## Spoken walkthroughs (ElevenLabs voice + recorded checks)

[Watch the recorded calls](https://jwad89.github.io/benefits-caseworker-copilot/demo/) or open an MP4 below. ElevenLabs generated and transcribed the audio. The Python service ran locally with a mock adapter, calendar and outbox. The diagrams follow each check. Across [16 recorded turns](docs/RESULTS.md), every action matched the script and the highest reply word error rate was 0.067.

| [![](docs/demo/video/poster_en.png)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#en) | [![](docs/demo/video/poster_es.png)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#es) | [![](docs/demo/video/poster_ar.png)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#ar) |
|---|---|---|
| **[English (1 call · 1:18)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#en)** · [MP4](docs/demo/video/demo_en.mp4)<br>AI disclosure → OTP + DOB gate → booking | **[Español (3 chapters · 3:21)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#es)** · [MP4](docs/demo/video/demo_es.mp4)<br>*usted*, Mexican *tú*, Rioplatense *vos* + human handoff | **[العربية المصرية (2 chapters · 2:30)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#ar)** · [MP4](docs/demo/video/demo_ar.mp4)<br>RTL Egyptian Arabic, loanwords + expedited SNAP |

**[Held-out results](docs/RESULTS.md)** met 15 of 17 targets. There were no cross-case leaks in 720 synthetic probes. The two misses were off-topic abstention (78% against 80%) and document flag recall (83% against 90%).

## Architecture and model choices

<details>
<summary>How does the voice assistant work?</summary>

In the recorded walkthroughs, Scribe v2 transcribes a synthetic caller. Python verifies identity and books an interview on a local mock calendar. Eleven v4 Turbo reads the result. A caseworker makes the eligibility decision.

</details>

<details>
<summary>What happens during a booking?</summary>

1. The [demo](bcc/voice_demo.py) turns a scripted line into audio. A local `MockElevenLabsAdapter` passes the transcript to the Python service.
2. A case number starts verification. The service checks a simulated one-time code and date of birth before tying that case to the session.
3. The [booking code](bcc/agent/service.py) accepts only an offered slot. It checks availability and reserves the time under one lock. If another caller got there first, it offers new times.
4. The local calendar records the booking. The mock outbox queues SMS and email confirmations. Neither is delivered.
5. Turbo speaks the reply. The demo transcribes it again to check what the caller would hear against the approved text.

</details>

<details>
<summary>Which ElevenLabs models are in the recordings?</summary>

The [recorded stack](bcc/voice.py) uses `elevenlabs/scribe-v2` for transcription and `elevenlabs/eleven-v4-turbo` for both voices through OpenRouter. The [Scribe v3 evaluation](eval/scribe_v3_check.py) used the ElevenLabs API directly.

</details>

<details>
<summary>Why keep Scribe v2 when v3 scored higher?</summary>

After a loanword fix, the [rescore](reports/scribe_v3_check.json) used 138 synthetic clips. A script matched if speech and typed input produced identical actions and replies. Agreement was **92.6% for Scribe v2**, **96.3% for Scribe v3** and **90.7% for Whisper large-v3**.

Both Scribe versions passed. The rule picked the cheaper passing version, v2. A pilot could test whether v3 prevents enough failures to justify its extra cost.

</details>

<details>
<summary>Why choose Turbo over standard v4 or Gemini?</summary>

The two ElevenLabs voices were within 0.02 on worst-case word error rate, so speed broke the tie. [Median time to generate a complete audio reply](reports/voice_stack_compare_after_fixes.json) was **0.91 s** for Turbo, **1.37 s** for standard v4 and **2.68 s** for Gemini 3.8 Flash TTS. These synthesis times exclude transcription, service processing and playback. End-to-end latency was unmeasured.

</details>

<details>
<summary>Why use OpenRouter, and what would a hosted agent add?</summary>

OpenRouter let the same scripts and Python rules run against different speech models. That helped isolate recognition, booking and speech errors. A [hosted ElevenLabs Agent](docs/GOING_LIVE.md) would be a next step. First test authenticated tools, interruptions, turn-taking and transfers in a browser with synthetic cases, then add telephony.

</details>

<details>
<summary>Does an LLM decide when to book? Where does retrieval fit?</summary>

Python routes the recorded calls using session state and explicit rules. The recordings skip policy search. For that separate feature, [Gemini Embedding 2](reports/embedding_bakeoff_tune.json) placed the right section in the top three most often on both English and Spanish tuning questions. Private case details come from the verified case record.

</details>

<details>
<summary>How were the voices chosen and checked?</summary>

The assistant uses the Sarah preset for English and Spanish. The George preset matches the masculine wording in the Egyptian Arabic script. Fixed presets made repeat tests easier. [Action checks and reply transcription](docs/RESULTS.md) catch routing and wording errors. Accent naturalness, clarity and tone still need native-speaker review.

</details>

## Design decisions and pilot readiness

- **Case access.** A rate-limited code and birth date unlock one case per session. [Webhook tools](bcc/agent/webhooks.py) reject caller-supplied case IDs.
- **Policy and documents.** The policy tool aims to quote dated SNAP sources or defer to a person. Document intake checks files before OCR, treats extracted text as data and records actions in an [HMAC hash chain](bcc/audit.py). See [design](docs/DESIGN.md) and [security controls](docs/SECURITY.md).

The [evaluation report](reports/final_holdout_2026-12-07_ar.json) covers 1,143 policy excerpts. All 296 checked sentences matched their cited sections. Document field accuracy was 94.2% across 208 fields. [Detailed results](docs/RESULTS.md) include cache effects on latency and the 38 seeded regressions caught in the mutation test.

**[Before a live pilot](docs/GOING_LIVE.md)**, test telephony and interruptions, integrate agency sign-in, and secure processor agreements and hosting approval. Measure routine-call resolution, wait time, first-pass packet completeness and caseworker time saved.

## Architecture & prompt-injection checks

- **[Interactive System Explorer](https://jwad89.github.io/benefits-caseworker-copilot/diagrams/explorer.html)** — clickable module graph, source-line links, 10 step-by-step walkthroughs, and offline/API switch.
- **[Guided Explainer](https://jwad89.github.io/benefits-caseworker-copilot/diagrams/explainer.html)** — plain-English trace of the main call and security checks.

![Caseworker inbox flagging a planted prompt injection while surfacing a cited income mismatch](docs/img/inbox.png)

## Run offline

The local tests use Python 3.11+ and synthetic data. Re-recording audio requires OpenRouter access.

```bash
git clone https://github.com/jwad89/benefits-caseworker-copilot && cd benefits-caseworker-copilot
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
.venv/Scripts/python -m pytest                     # 17 tests skip without the OCR cache
.venv/Scripts/python -m eval.mutation_check        # checks seeded regressions
```

Entry points: `python -m bcc.agent --demo` (text assistant), `python -m bcc.inbox` (one-time sign-in caseworker inbox), `python -m bcc.voice_demo` (re-records spoken demo via OpenRouter).

---
© 2026 John Mawad. All rights reserved for original project material. Shared publicly for portfolio review and technical evaluation only. Commercial use, copying, or redistribution require written permission beyond rights granted by applicable terms or licenses.
