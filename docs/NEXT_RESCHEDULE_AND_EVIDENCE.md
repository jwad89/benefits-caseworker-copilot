# Next feature: missed-interview rescheduling, with an evidence log

Status: planned, not built. Decided 2026-12-07. Synthetic data only.

## Why this feature

The copilot helps with an application and pre-checks documents. A common way applications fail comes after that: the applicant misses the eligibility interview. The office then sends a notice of missed interview, and if nobody answers, the case is denied.

This feature handles that step. It also keeps the copilot in its existing role: it helps with scheduling and never runs the interview or decides eligibility.

## What it does

1. **Input:** a synthetic case whose interview is marked "missed", plus the date the office sent the missed-interview notice.
2. **Call or text the applicant** in their chosen language, using the existing ElevenLabs speech stack and the English, Spanish and Egyptian Arabic scripts. Offer open interview slots from a synthetic schedule.
3. **Book the slot**, or record why not (no answer, wrong number, declined, needs a caseworker).
4. **Hand off to a person** whenever the applicant asks something about eligibility, or the call goes outside scheduling.
5. **Write one evidence record per contact:** time, channel, language, notice date, the slot offered, the outcome, the policy section cited, and the transcript hash. A quality-control reviewer should be able to follow the trail without asking anyone.

## Policy to verify before building

Read these from the source and cite each by section. Do not rely on memory.

- **Federal rule.** The SNAP interview and notice-of-missed-interview requirements, believed to be in 7 CFR 273.2(e)(3). Confirm the exact section.
- **Virginia SNAP manual.** The missed-interview notice, the deadline for the applicant to reschedule, and what happens when the deadline passes. Anchor each to the manual's table-of-contents links, as the existing parser already does.
- **Other states, for comparison only.** Georgia PAMMS 3105, Illinois WAG 17-04-03-b and the New York guide also require a missed-interview notice and a reschedule when the applicant responds. These were seen in search results on 2026-12-07 and have not been opened in full.

## Evaluation (set the bars before writing any code, as with the voice-stack comparison)

- **Booking correctness:** the booked slot matches the applicant's stated availability. Bar: [SET BEFORE RUN].
- **Hand-off recall:** every eligibility question goes to a person. Bar: 100% on the holdout set.
- **Evidence completeness:** every contact record has all required fields. Bar: 100%.
- **Language parity:** booking correctness in Spanish and Egyptian Arabic stays within [SET BEFORE RUN] points of English.

## Out of scope

- Live calls to real people.
- Real case data.
- Hosted deployment.
- Any eligibility decision.

## Related prior art

Medical scheduling vendors already sell waitlist backfill and rescheduling, matched by visit type and length. This feature is not presented as new scheduling technology. The work being demonstrated is doing it under a benefits office's notice rules, in the caller's language, with an audit trail.
