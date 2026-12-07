# ElevenLabs: the decision John needs to make

**Status, 2026-12-06:** nothing has been created and nothing has been sent. No ElevenLabs account, no agent, no phone number, no API key and no paid call. The applicant assistant runs behind `MockElevenLabsAdapter` (`bcc/agent/adapter.py`), which never leaves the process (`network_calls` stays 0). The config it would use is in `deploy/elevenlabs/agent_config.example.json`, and a test checks that it declares exactly the tools the mock uses.

## Recommendation

Approve items 1, 2 and 5 only, for a **browser-only demo with no phone number**. That gives a recruiter a real voice to talk to, in English or Spanish, at the lowest cost and with the least exposure. Telephony (item 4) adds a second vendor and a per-minute bill and shows nothing new. Leave it out unless you want a call-in demo.

## What would be created, and what each item exposes

| # | Item | What it is | What you'd be agreeing to |
|---|---|---|---|
| 1 | ElevenLabs account and API key | Sign-up and a key stored in a local `.env` file (git-ignored) | Accepting ElevenLabs' terms. You create the account and the key yourself; an agent never handles the password. |
| 2 | One agent | `agents.create` with the example config: system tools `language_detection`, `transfer_to_number`, `end_call`; Spanish via `language_presets` | A hosted agent on your account that bills by usage. |
| 3 | Webhook tools hosted somewhere | `send_verification_code`, `book_interview`, `send_confirmation` need a public HTTPS URL. Today they are `PLACEHOLDER.invalid`. | Picking a host (e.g. a free Cloudflare Worker or a tunnel to this machine). That is a deploy, so it needs your word under the push/deploy rule. Without it, the voice demo can talk and transfer but cannot send codes or book. |
| 4 | Phone number (optional) | ElevenLabs imports a number from Twilio, Exotel or a SIP trunk (`POST /v1/convai/phone-numbers`) | A second paid account (Twilio) and a public number anyone can call. |
| 5 | Data retention | `platform_settings.privacy`: `record_voice`, `retention_days` (default -1 = keep forever), `zero_retention_mode`, `delete_transcript_and_pii` | The defaults keep audio and transcripts with no time limit. The example sets audio off and 30 days. All test calls must use synthetic cases only, never a real person's data. |
| 6 | Post-call webhook (optional) | `platform_settings.workspace_overrides.webhooks.post_call_webhook_id`: sends transcripts to an endpoint | Another public endpoint receiving transcripts. Skip it for the demo; the local audit log already covers the mock. |

## Costs

**Unknown.** No pricing page was opened in this session. Before approving, check https://elevenlabs.io/pricing for the Agents per-minute rate and plan minimums. If you add item 4, check Twilio's number and per-minute rates as well. A 2-minute recruiter demo uses only a few minutes of agent time, but the plan minimum may be the real cost.

## What switching from the mock to the live agent takes (about half a day)

1. Write `ElevenLabsAdapter` with the same two methods as `VoiceAgentAdapter`, using the official SDK (`elevenlabs` on PyPI).
2. Create the agent from the example config. Read the agent back and diff its tools against `SYSTEM_TOOLS` and `WEBHOOK_TOOLS`.
3. Deploy the three webhook endpoints (item 3). Each one verifies a shared secret and accepts only synthetic case ids (`C-1xxx`).
4. Run the existing agent eval (`python -m eval.run --suite agent`) against both adapters. Voice adds speech-to-text error, so expect the dialect score to drop. Record the live numbers in docs/RESULTS.md next to the mock numbers.

## Facts this rests on

These are Evidence: the ElevenLabs docs read through context7 (`/websites/elevenlabs_io`) on 2026-12-06. They cover agents.create, the system tools, webhook tool `api_schema`, `PrivacyConfigInput`, zero retention mode, and the phone-number import providers. Recheck them before any use: the API changes often.
