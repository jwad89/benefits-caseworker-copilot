# Going live: from the mock adapter to a hosted voice agent

**Status, 2026-12-07.** The applicant assistant still runs behind `MockElevenLabsAdapter` (`bcc/agent/adapter.py`). It never leaves the process, and `network_calls` stays 0. No ElevenLabs account, agent, phone number or webhook exists.

What is real is the voice. `python -m bcc.voice_demo` records four synthetic phone calls:

- the caller's line is synthesized and transcribed by speech-to-text
- the agent answers from what it heard
- the reply is spoken in a voice set to the caller's region

All of it goes through OpenRouter, one pay-per-call key. The recording is committed in `docs/demo/`, and [RESULTS.md](RESULTS.md#voice) has the numbers.

## Why OpenRouter and not an ElevenLabs account, for now

- **One key, no second account.** OpenRouter serves speech models from several vendors, ElevenLabs `eleven-v3` among them. So the voices could be compared without signing up anywhere new.
- **The voice was chosen by measurement, not by brand.**
  - `eval/voice_bakeoff.py` compared four set-ups: Gemini 3.8 Flash TTS, Gemini 2.5 Pro TTS, ElevenLabs v3 with an accent tag, and ElevenLabs v3 with no steering as a control.
  - Each read Spanish sentences that contain no regional words, and five audio models named the accent blind.
  - Gemini 3.8 Flash TTS was the only set-up whose intended accent was named above chance. Only one judge did so, and it is from the same vendor (5 of 6 dev clips, 4 of 6 holdout clips).
  - The four independent judges mostly answered "neutral" for every candidate.
  - So the accent match is a measured signal, not a proven one. A native-speaker listening test is the real check, and it has not been done.
- **What a hosted agent adds** is turn-taking, barge-in, telephony and a hosted endpoint. The demo does not need those to show the conversation.

## What a hosted ElevenLabs agent would need

| # | Item | What it is | What the account owner agrees to |
|---|---|---|---|
| 1 | Account and API key | Sign-up, and a key kept in a local, git-ignored `.env` | ElevenLabs' terms. The owner creates the account and key; no agent handles the password. |
| 2 | One agent | `agents.create` with `deploy/elevenlabs/agent_config.example.json`: system tools `language_detection`, `transfer_to_number`, `end_call`; Spanish via `language_presets` | A hosted agent that bills by usage. |
| 3 | Webhook host | `send_verification_code`, `book_interview` and `send_confirmation` need a public HTTPS URL. Today they are `PLACEHOLDER.invalid`. | A deploy, for example a Cloudflare Worker. Without it the agent can talk and transfer, but cannot send codes or book. |
| 4 | Phone number (optional) | A number imported from Twilio, Exotel or a SIP trunk (`POST /v1/convai/phone-numbers`) | A second paid account, and a public number anyone can call. |
| 5 | Data retention | `platform_settings.privacy`: `record_voice`, `retention_days` (the default -1 keeps data forever), `zero_retention_mode` | The example turns audio recording off and keeps data for 30 days. Every test call uses synthetic cases only. |
| 6 | Post-call webhook (optional) | Sends transcripts to an endpoint | Another public endpoint. The local audit log already covers the demo. |

The recommendation is items 1, 2 and 5 only: a browser demo with no phone number. **Cost: Unknown.** Check the current ElevenLabs Agents pricing page before approving.

## The switch, step by step (about half a day)

1. Write `ElevenLabsAdapter` with the same two methods as `VoiceAgentAdapter`, using the official `elevenlabs` SDK.
2. Create the agent from the example config. Read it back, and diff its tools against `SYSTEM_TOOLS` and `WEBHOOK_TOOLS`.
3. Deploy the three webhooks. Each one checks a shared secret and accepts only synthetic case ids (`C-1xxx`).
4. Run `python -m eval.run --suite agent` against both adapters. Then run the spoken round trip in `bcc/voice_demo.py` against the live agent. Record both sets of numbers in RESULTS.md.

The field names above come from the ElevenLabs docs as read through context7 on 2026-12-06. Recheck them before any use, because the API changes often.
