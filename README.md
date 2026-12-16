# Benefits Caseworker Copilot

**High-volume status checks, interview scheduling, and missing-document calls tie up county SNAP caseworkers and leave multilingual families on hold.** This prototype offloads routine phone intake in **English, Spanish, and Egyptian Arabic** and pre-checks uploaded pay stubs and leases—freeing merit-staff caseworkers for complex interviews while keeping every eligibility decision with a human ([7 CFR 272.4](https://www.ecfr.gov/current/title-7/section-272.4)).

## Spoken walkthroughs (ElevenLabs voice + live gate trace)

Click any walkthrough to open the **[interactive demo player](https://jwad89.github.io/benefits-caseworker-copilot/demo/)** or play the MP4 directly—every turn runs real ElevenLabs speech-to-text (`scribe-v2`) and synthesis (`eleven-v4-turbo`) synced to the active architecture node as each guardrail fires (`16/16` turns took the intended action; max reply WER `0.067`).

| [![](docs/demo/video/poster_en.png)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#en) | [![](docs/demo/video/poster_es.png)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#es) | [![](docs/demo/video/poster_ar.png)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#ar) |
|---|---|---|
| **[English (1 call · 1:18)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#en)** · [MP4](docs/demo/video/demo_en.mp4)<br>AI disclosure → OTP + DOB gate → booking | **[Español (3 chapters · 3:21)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#es)** · [MP4](docs/demo/video/demo_es.mp4)<br>*usted*, Mexican *tú*, Rioplatense *vos* + human handoff | **[العربية المصرية (2 chapters · 2:30)](https://jwad89.github.io/benefits-caseworker-copilot/demo/#ar)** · [MP4](docs/demo/video/demo_ar.mp4)<br>RTL Egyptian Arabic, loanwords + expedited SNAP |

## Design decisions & business value

- **Server-held auth & webhook tools (`bcc/agent/webhooks.py`):** Voice is never treated as identity. A 6-digit OTP + birth date (rate-limited per case across calls) unlocks one case per session; tool gateways reject caller-supplied case IDs and keep secrets out of prompts and logs (`0` leaks across `720` cross-case and pre-auth probes).
- **Extractive citations or human handoff:** Policy Q&A returns verbatim sentences from `1,143` dated federal/Virginia SNAP excerpts (`100%` of `296` sentences matched cited sources; `364 ms` p95 latency, `63 ms` cached, `822 ms` cold-start p95)—or abstains and transfers to a person.
- **Untrusted document pre-check & tamper-evident audit:** Uploaded leases and pay stubs pass file/pixel intake limits and OCR as data, never instructions (`94%` field accuracy, `0%` false alarms, planted prompt injections isolated), writing every action to an HMAC hash-chained log.
- **What was cut, honest edges & pilot KPIs:** Live telephony/barge-in (`MockElevenLabsAdapter`; see [docs/GOING_LIVE.md](docs/GOING_LIVE.md)), agency SSO, signed processor agreements, and agency-approved hosting are scoped for phase 2 ([docs/SECURITY.md](docs/SECURITY.md)). Held-out eval met **15/17 pre-registered targets** (`277` tests, `38/38` seeded control mutations caught) and keeps **2 misses visible** (`78%` off-topic abstention vs. `80%`; `83%` degraded-scan recall vs. `90%`, both routed to a caseworker; native accent quality **Unknown** pending native-speaker review). **Pilot success metrics:** routine-call containment, hold-time reduction, first-pass packet completeness, and caseworker minutes saved ([docs/RESULTS.md](docs/RESULTS.md) · [docs/DESIGN.md](docs/DESIGN.md)).

## Architecture & prompt-injection proof

- **[Interactive System Explorer](https://jwad89.github.io/benefits-caseworker-copilot/diagrams/explorer.html)** — clickable module graph, source-line links, 10 step-by-step walkthroughs, and offline/API switch.
- **[Guided Explainer](https://jwad89.github.io/benefits-caseworker-copilot/diagrams/explainer.html)** — plain-English trace of the main call and security checks.

![Caseworker inbox flagging a planted prompt injection while surfacing a cited income mismatch](docs/img/inbox.png)

## Run offline

Requires Python 3.11+ (runs offline with committed vectors and synthetic data; no API key required).

```bash
git clone https://github.com/jwad89/benefits-caseworker-copilot && cd benefits-caseworker-copilot
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
.venv/Scripts/python -m pytest                     # 277 tests
.venv/Scripts/python -m eval.mutation_check        # 38/38 control regressions caught
```

Entry points: `python -m bcc.agent --demo` (text assistant), `python -m bcc.inbox` (one-time sign-in caseworker inbox), `python -m bcc.voice_demo` (re-records spoken demo via OpenRouter).

---
© 2026 John Mawad. All rights reserved for original project material. Shared publicly for portfolio review and technical evaluation only. Commercial use, copying, or redistribution require written permission beyond rights granted by applicable terms or licenses.
