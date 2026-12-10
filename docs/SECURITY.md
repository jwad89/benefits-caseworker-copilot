# Security: what was reviewed, what changed, what is still open

**Short version.** As a public demo on synthetic data, this is fine to run and to show. It is not ready for real applicant data, and code alone cannot make it ready: a pilot also needs the agency's sign-on, signed agreements with every company that would see applicant data, and an approved place to host it.

A security review on 2026-12-09 read the code against a fixed method (secrets, dependencies, pipeline, infrastructure, web surface, AI-specific risks). It found five high and six medium issues that would block a real pilot. The table says what was done about each. Every "fixed" row has a test, and `python -m eval.mutation_check` switches each control off in turn and confirms a test fails: 38 of 38, once `python -m eval.run` has built the synthetic cases and the OCR cache. On a fresh clone the inbox tests skip, so the check reports fewer.

A second reviewer then attacked the fixes the same day. It found one real bypass (a message listing every possible birth date passed the date check), which is fixed, and several gaps that are fixed or stated below as limits.

## What the review found and what was done

| # | Finding | Status | What changed | Test |
|---|---|---|---|---|
| H1 | The planned hosted voice agent kept the identity rule in a prompt, and its tools took a case id from the model. A caller could say "book an interview for case C-1007". | Fixed in the design and in code. Nothing is deployed. | `bcc/agent/webhooks.py` is the server side. It finds the session by the platform's conversation id, keeps which case that conversation proved, checks the code and birth date itself, and refuses any argument a tool does not declare. No tool except "send a code" accepts a case number. | `tests/test_identity_limits.py` |
| H2 | Three wrong tries were counted per session, so calling back reset them. Each case number spoken sent another text. Codes never expired. | Fixed | Wrong answers are counted per case across sessions for 30 minutes. A case's phone gets at most 3 texts in that window, and repeating the number does not text again. One call can start at most 3 checks. A code lasts 10 minutes and works once. The birth date must be the only date in the answer, and a message is cut at 1,000 characters. **Limits:** the counts are kept in memory and reset when the program restarts. Someone who knows only a case number can give three wrong answers and keep the real applicant locked out, or use up the case's texts; the applicant is sent to a person. Whether that trade is acceptable is the agency's decision. | `tests/test_identity_limits.py` |
| H3 | The caseworker inbox had no sign-in, and the log said "caseworker-demo" for everyone. | Partly fixed | Nothing is served without a session started from a one-time link. The person is named, and the name and client address go on every log entry. An optional caseload limits the cases. **Still open:** this is one person on one laptop. A pilot needs the agency's single sign-on with a second factor, roles and assigned caseloads. | `tests/test_inbox_access.py` |
| H4 | Caller speech, transcripts and questions go to outside companies (OpenRouter, then ElevenLabs and Google) with no agreement in place. | Not fixable in code | Added a switch, `BCC_LOCAL_ONLY=1`, that turns every outside call off; search then runs on the local index. **Still open:** a signed agreement with each company that would see applicant data (no training on it, a retention limit, US-only handling), or models run inside the agency's own environment. | `tests/test_data_boundary.py` |
| H5 | The audit log's hash chain had no key, so anyone who could write the file could re-hash it after an edit. Two writers forked the chain. A cut tail went unnoticed. | Fixed, with a stated limit | Entries are HMAC-SHA256 under a key kept outside the repository, numbered, and appended under a file lock. A torn last line does not stop the log and is reported by the check. `python -m bcc.audit head` gives a count and hash to store elsewhere, and `verify --count --hash` catches a cut tail. **Limits:** without that stored count and hash, a cut tail, an older copy of the log, or another log written under the same key all still verify, and nothing stores the head for you. The key is on the same machine as the app. A pilot keeps it in a secrets manager and sends the head to write-once storage. | `tests/test_audit_keyed.py` |
| M1 | A web page could re-point its own hostname at 127.0.0.1 and read the inbox (DNS rebinding). Questions travelled in the URL. | Fixed | Requests for any other Host are refused. Questions go by POST with a per-session token and a size cap. Pages cannot be framed or cached. The case list, each case view and each document image are logged. | `tests/test_inbox_access.py` |
| M2 | Session ids were 48 and 32 bits and never expired. | Fixed | Ids are 128 bits. A session loses its verified case after 15 idle minutes or 60 minutes in all. Session tables are bounded, and a conversation can be ended. | `tests/test_identity_limits.py` |
| M3 | Two callers could book the same interview slot. | Fixed for one process | The slot is checked and taken under a lock; the second caller is offered new times. **Still open:** a pilot needs a database with transactions. | `tests/test_identity_limits.py` |
| M4 | Document images were decoded with no size, type or pixel limit. | Fixed, with a stated limit | Size, file type and image dimensions are checked from the header before OCR runs. A cut-off image and a file type that cannot be read (a PDF, a GIF) are refused the same way. A refused file becomes a `document_rejected` flag for a person and is never sent to the browser. **Limit:** this is not a sandbox or a virus scan. | `tests/test_intake_limits.py` |
| M5 | API keys loaded from `.env` were inherited by helper programs such as ffmpeg. | Fixed | Helpers start with `child_env()`, which drops every variable whose name contains KEY, TOKEN, SECRET, PASSWORD or CREDENTIAL. A secret under another name would pass. **Still open:** a pilot uses a secrets manager, not a `.env` file. | `tests/test_data_boundary.py` |
| M6 | A live question's embedding was appended to a file that is committed to git. | Fixed | A live question's vector is not written to disk or kept in memory. Only the evaluation's public test questions are cached. **Still open:** the voice demo keeps transcripts in a git-ignored `.cache` folder. | `tests/test_data_boundary.py` |
| L1 | No lockfile with hashes, no advisory scan, no CI. | Partly fixed | `requirements.lock` pins 27 packages (the six named ones and what they pull in) with hashes; install with `pip install --require-hashes -r requirements.lock`. **Still open:** no advisory scan has been run and there is no CI. | |
| L4 | The handoff phone number was written into the code. | Fixed | It comes from `BCC_HANDOFF_NUMBER` and must be a full international number; the default is a fictional 555 number. | `tests/test_identity_limits.py` |

## Settings

| Setting | What it does | Default |
|---|---|---|
| `BCC_AUDIT_KEY` | Audit chain key, 64 or more hex characters | Unset: a key file is created in your user state folder, outside the repository |
| `BCC_AUDIT_KEY_FILE` | Where that key file lives. A path inside the repository is refused | per-user state folder |
| `BCC_INBOX_ACTOR` | The named person using the inbox | your operating-system user name |
| `BCC_INBOX_CASELOAD` | Case ids this person may open, for example `C-1001,C-1004` | all synthetic cases |
| `BCC_HANDOFF_NUMBER` | Where a handoff transfers to, for example `+15715550100` | `+1-555-0100` (fictional) |
| `BCC_LOCAL_ONLY` | `1` turns off every call to an outside service | off |

## Before real applicant data

Code is the smaller part. In rough order:

1. **Ask the agency whether federal tax information will touch the system.** If yes, IRS Publication 1075 applies and the hosting choice narrows. Keep tax data out of the copilot.
2. **Agreements.** A data-sharing agreement with the agency, and a signed agreement with every company in the data path. SNAP applicant information may be used and disclosed only for listed purposes ([7 CFR 272.1(c)](https://www.ecfr.gov/current/title-7/section-272.1), read 2026-12-09).
3. **Hosting.** An environment the agency accepts, with each processor listed and approved.
4. **Sign-on.** The agency's single sign-on with a second factor, roles and assigned caseloads in front of the inbox.
5. **Applicant identity.** Whatever the agency's policy requires. The limits here follow NIST SP 800-63B-4 for out-of-band codes (10 minutes, single use, attempt limits that a new code does not reset). The same document treats codes sent by text as a restricted method, and date of birth is a weak second factor. Accepting either is the agency's decision.
6. **Audit.** The key in a secrets manager, the head anchored off the machine, a retention period from the agency's records policy.
7. **Retention.** No transcripts, recordings or document images kept past an agreed period, and deletion tested.
8. **Engineering.** A database, rate limits at the network edge, a secrets manager, a dependency scan in CI, an isolated worker for document decoding, and a penetration test by someone independent.

## Not done

- **No person has reviewed this.** The findings, the fixes and the second review were all done by AI models, the second one in a fresh session with no part in writing the fixes. A security engineer should check them before anyone relies on this page.
- **No deployment exists**, so the hosted-agent design (H1) is tested as code, not against a live platform. The example agent config follows the ElevenLabs tool schema as read on 2026-12-09; recheck it before use.
- **Dependencies (L1):** the hash-locked file exists, but no advisory scan was run against it and there is no CI.
- **The published git history was not scanned for secrets** as part of this work.
- **State-specific rules** were not checked: the agency's state is not named.
