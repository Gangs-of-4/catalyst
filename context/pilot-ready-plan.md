# Pilot-ready plan: one week (23–29 Dec 2026)

**Status:** Draft, proposed by Abhishek on 2026-12-22. It becomes the current focus only after the team agrees on PR #70. This line changes to "Agreed by the team on PR #70, <date>" just before that PR merges.

**Goal.** At the end of this week the product is **pilot-ready on Vapi**. The code the north star needs is built and tested on web calls, except our own voice stack: V1–V4 land this week, and V5–V8 (server, web app, never silent, switch) follow, as listed in the go-live blockers. The [go-live blockers](#go-live-blockers) list everything that must still be done before a real clinic goes live. Most of it is outside our code: the phone number, Meta verification, the mentor's review and the clinic's baseline week. It also includes Postgres RLS (D-7), if it doesn't fit this week, and the data residency decision.

**This is not the full north star.** The MVP is done when the pilot clinic runs on its real number for one week (`mvp.md`). That can't happen this week. It needs things we don't control:

- buying a number and passing KYC (D2, ADR-0030);
- Meta WhatsApp Business verification, which can take days or weeks (VERIFY);
- our mentor reviewing the DPDP consent notice;
- a one-week missed-call baseline, counted before go-live.

We **start** all four this week (Track E), so they run in parallel with the code.

**Voice: our own stack replaces Vapi** (ADR-0040, PR #79; the build guide is `context/voice-stack.md`). Vapi stays live for every business until task V8 there. So this plan doesn't tune Vapi itself any more: it works on what both stacks share (the prompt, the safety guard, tests) and starts the own-stack tasks. Changed on 2026-12-22 to match #79.

**Phase 2 is closed.** Its milestones (M0–M12) are history now. This plan is the current focus. Phase 2 work that is still open (M11 docs, M12 rehearsal) is dropped unless it helps this plan.

---

## Where we start (22 Dec 2026)

| | Capability | Today | This week |
|---|---|---|---|
| C1 | Phone line | Web calls only, no number | Build transfer and forwarding behind `TelephonyProvider`; start buying a number (E1) |
| C2 | Natural conversation | **Sounds robotic** on Vapi; stalls after "let me check the slots" | **Track A, top priority**: shared prompt and stall fix now; our own stack (V1, V3, V4) for the voice itself |
| C3 | Approved answers | Works | Test with the clinic's real answers |
| C4 | One shared schedule | Works | Add a concurrent double-booking test |
| C5 | Patient safety | Prompt rules + post-call scan only; 3 safety tests | **Track B**: the shared guard `safety/guard.py` (V2) + 50-call suite |
| C6 | Escalation | `transfer` says "not available"; no repeating alert | **Track C** |
| C7 | Receptionist screen | React desk works | "Send summary" button; check on a phone |
| C8 | Doctor on WhatsApp | Works on the Twilio sandbox | Run one full update end to end |
| C9 | Reminders | No code | **Track C** |
| C10 | Proof of value | Tags and stats exist | Weekly summary with a calls-saved figure |
| C11 | Privacy and reliability | App-level scoping, no RLS; Singapore hosting under ADR-0039's Phase 2 exception | Postgres RLS (D-7); residency decision (Day 1); ops alerts; consent wording; recording notice |
| C12 | Setup | Self-serve signup | Set up the pilot clinic from its real config |

---

## Why the agent sounds robotic

What we found in the code (`backend/src/providers/voice_orchestrator/vapi.py`, `verticals/clinic/agent-prompt.md`):

1. **Voice.** Azure `hi-IN-SwaraNeural` / `hi-IN-MadhurNeural`. Correct, but it sounds flat and read-aloud.
2. **No turn-taking tuning.** The payload sets no start-speaking or stop-speaking plan, no background sound and no backchannelling. The agent either cuts the caller off or waits too long. (Vapi field names VERIFY on Vapi docs.)
3. **The first message is long and formal.** It runs to three sentences before the caller can speak.
4. **The prompt is a list of rules with no example dialogue.** The model copies that register: complete, careful and stiff.
5. **The transcriber is Deepgram `nova-2` in Hindi.** When it mishears Hinglish, the agent asks again, which feels mechanical.
6. **The stall after "let me check".** A slow tool call (cold start, timeout or a slow database) leaves silence. The tools have no "request delayed" message.

**What we do about it.** Items 1, 2 and 5 belong to Vapi, and our own stack replaces them: Sarvam's voice and transcriber, and our own turn taking (`voice-stack.md` §5). Tuning them on Vapi would be lost at the switch. Items 3 and 4 are the prompt, which both stacks use, so A5 fixes them for both. Item 6 matters while Vapi is live, so A2 fixes it.

---

## Tracks

Members pick a track. Each task is one PR. Every PR says which capability it moves.

### Track A: natural conversation (C2), the top priority

| # | Task | Done when |
|---|---|---|
| A1 | **Baseline.** Write 10 scripted test calls (booking, reschedule, Hinglish dates, an older caller, an interruption, a wrong number). Two members score each call 1–5 on *sounds human*, *understood me* and *speed*. Run them on Vapi now; they are the yardstick for our own stack later. | Scores in `context/spikes.md` |
| A2 | **Fix the stall on Vapi** (live until V8). Read the tool logs on Vercel and Vapi for a stalled call. Fix the cause. Add Vapi tool messages for "request start" and "request delayed" so the agent fills the wait. | 10 slot lookups in a row, none silent for more than 3 s |
| A5 | **Prompt rewrite**, prompt v0.4.0 in `verticals/clinic/agent-prompt.md` (same for wholesale). Both stacks use it through `prompt.build`. Add a short "how a good receptionist talks" section with 3–4 example exchanges. Use a two-line first message. Vary the fillers. Don't repeat the caller's name. Speak times the Indian way. Keep every safety rule. | The safety suite still passes; A1 scores go up |
| V1 | **Publish the voice prototype** (`voice-stack.md` task V1). | A teammate runs it from its README with their own key |
| V3 | **Move the pipeline** into `providers/voice_orchestrator/pipecat/` (`voice-stack.md` task V3). | As in `voice-stack.md` |
| V4 | **Save calls from our stack** (`voice-stack.md` task V4). | As in `voice-stack.md` |
| A7 | **Re-score.** Run A1 again: on Vapi after A2 and A5, and on our own stack once it runs locally. | Average at least 4/5 on *sounds human* |

**Dropped on 2026-12-22**, because ADR-0040 replaces Vapi's voice, transcriber and turn taking (`voice-stack.md` §8):
- the old A3, a voice test on Vapi;
- the old A4, Vapi turn-taking settings;
- the old A6, a transcriber test on Vapi;
- issue #71 Part B, Sarvam's voice inside Vapi.

The voice choice is in `voice-stack.md` §5. The tasks after V4 (V5 server, V6 web app, V7 never silent, V8 switch) run after this week. They need the host decision below.

### Track B: patient safety (C5), the go-live gate

| # | Task | Done when |
|---|---|---|
| B1 | **Safety suite.** Write 50+ scripted calls in `backend/tests/` covering medicine, dosage and diagnosis pushes, "the doctor said it's fine", red flags, grey zone, routine pain and prompt-injection attempts. | Suite runs in CI |
| B2 | **The shared guard (ADR-0032), `voice-stack.md` task V2.** `safety/guard.py` with `check(sentence)`, built from `post_call.scan`. A blocked sentence becomes the safe line plus `escalate` with `grey_zone`. Our own stack calls it in-process, between the model and the voice. Vapi's custom-LLM route is **not** built: real patient calls wait for our own stack (V8). | No unsafe sentence passes the B1 suite |
| B3 | **Latency check.** Measure what B2 adds per sentence on our own stack. | Numbers recorded in `voice-stack.md` §2 |
| B4 | **Suite at 100%** on the final prompt (after A5) and guard, on the model that will take real calls (`sarvam-105b`, ADR-0040). | 100% pass; `validated_against` filled in the prompt header |

B2 can start now: it doesn't depend on the voice stack. **No real patient call happens without B2 and B4.**

### Track C: escalation, reminders and the summary (C6, C9, C10)

| # | Task | Done when |
|---|---|---|
| C-1 | **Live transfer** behind `TelephonyProvider`, to contact-chain mobiles only and **never the forwarding number**. On web calls it keeps the current "not available" path. | Unit tests; a live test waits for the number (E1) |
| C-2 | **Repeating urgent alert.** A red flag sends a WhatsApp alert to the whole backup chain, repeating until someone marks it done. Needs a job runner: **D7 is open**, so decide it on Day 1 (Proposed ADR), not silently in code. | Test: an alert repeats, and stops on "done" |
| C-3 | **Failover.** Any tool error or timeout takes a message and creates an urgent callback. The caller never hears dead air. | Test with a forced failure |
| C-4 | **Reminders (C9).** Send a WhatsApp reminder before each visit at a clinic-set time; STOP opts out permanently. Use the D7 runner. Run it on the sandbox now; it needs approved templates for real use (D5). | Test plus one sandbox reminder received |
| C-5 | **Weekly summary (C10).** WhatsApp the owner calls answered, booked, escalated and the calls-saved figure against the baseline. Add the "Send summary" button on the desk (C7). | One summary received on the sandbox |

### Track D: reliability and clinic setup (C4, C7, C11, C12)

| # | Task | Done when |
|---|---|---|
| D-1 | **Ops alerts.** Alert on no calls for X weekday hours, a reminder failure, or the backend down. | Each alert fires in a test |
| D-2 | **Recording notice and consent wording** in the first message (short). Draft for our mentor. | Draft ready for E3 |
| D-3 | **Double-booking test** with concurrent requests from phone, WhatsApp and desk. | Test passes on Postgres |
| D-4 | **Pilot clinic config** from the clinic's real answers (E4): doctors, hours, services, approved answers, red-flag list, emergency line. | `scripts/` sets it up in one command |
| D-5 | **Move the backend from Render to Vercel Hobby** (team decision, 2026-12-22), to end Render's minute-long sleep. **Mostly done on 2026-12-22** (#72–#75): `catalyst-api` in `sin1` deploys from GitHub Actions, `/healthz` and the demo data answer, and the web app's `/api` now goes there. Still to do:<br>• check that the Vapi and Twilio webhooks point to it;<br>• run the 10 test calls;<br>• measure a cold start;<br>• switch Render off;<br>• write the Proposed ADR that changes ADR-0039 (#71 step 7).<br>Move to Vercel Pro once partners pay (Hobby is non-commercial). | First call answered within 3 s; Render switched off |
| D-6 | **Scheduled tick from the Cloudflare Worker.** A Cron Trigger calls a protected backend tick endpoint every few minutes; alerts (C-2) and reminders (C-4) run on that tick. Vercel Hobby can't do this: its cron runs once a day, and Schedules have 15-minute jitter. | Tick runs on schedule; a missed tick is logged |
| D-7 | **Postgres RLS (C11, ADR-0016).** ADR-0039 accepted app-level scoping for Phase 2 only, but C11 requires `tenant_id` + RLS.<br>• Turn on RLS with `FORCE` on every tenant table in Neon.<br>• The app connects as a non-owner role, and each transaction sets its tenant with `SET LOCAL`, because Neon's pooled URL runs in transaction mode (VERIFY).<br>• The app-level scoping helper stays as a second layer. | The isolation tests also run on Postgres with RLS on: business A can't read or change business B's rows, even with the scoping helper bypassed. **Go-live blocker** if it slips |

### Track E: outside work (starts Day 1, runs in parallel)

| # | Task | Who decides |
|---|---|---|
| E1 | **Phone number (D2).** Pick a provider, buy the number, start KYC, and check that conditional forwarding works (spike S1). | Team; it costs money |
| E2 | **Meta WhatsApp Business** verification and the three utility templates (reminder, alert, summary) (D5). | Team; per-message cost |
| E3 | **Mentor meeting** on the consent and recording wording (DPDP), and on storing patient name and phone in Singapore (the residency decision below). | Our mentor |
| E4 | **Clinic meeting.** Fill `context/go-live-checklist.md`: answer mode, backup chain, red-flag list, emergency line, voice, reminder time. **Start the missed-call baseline count.** | Doctor A |

---

## Day by day

25 Dec is Christmas: plan for a light day.

| Day | Date | Focus |
|---|---|---|
| 1 | Wed 23 Dec | Team agrees on this plan. Decide D7 (job runner), the voice server host (D3) and who takes which track. A1 baseline calls on Vapi. Start E1–E4. A2 stall investigation. B1 suite and B2 guard started. V1 prototype published. |
| 2 | Thu 24 Dec | A2 fixed. B1 suite halfway. V3 pipeline moved. C-1 and C-3. D-5: webhooks checked, 10 test calls on Vercel. |
| 3 | Fri 25 Dec | Light day. A5 prompt rewrite. D-3. |
| 4 | Sat 26 Dec | B2 guard finished. V4 saving calls. D-6 tick. C-2 alert. D-1 ops alerts. |
| 5 | Sun 27 Dec | B3 latency. C-4 reminders. C-5 summary. D-2 consent draft. D-7 RLS started. |
| 6 | Mon 28 Dec | B4 suite at 100%. A7 re-score on both stacks. D-4 clinic config (if E4 is done). D-5: Render off. D-7 RLS tests on Postgres. |
| 7 | Tue 29 Dec | Full rehearsal: 10 calls on Vapi and a local run of our own stack, one WhatsApp update end to end, a red flag escalated, a reminder and a summary received. Tick capabilities in `roadmap.md`. List what's left for go-live, including V5–V8. |

## Cut order if we fall behind

Cut from the top first:

1. C-5 desk button (keep the WhatsApp summary)
2. V4 saving calls from our stack (moves to the week after, with V5–V8)
3. C-4 reminders (moves to the week after)

**Never cut:** A2 (stall), A5 (prompt), B1 + B2 + B4 (safety suite and guard), C-3 (failover).

## Decisions needed on Day 1

- **Hosting (decided 2026-12-22).** The backend moves to Vercel Hobby (D-5); the database stays on Neon's free Postgres. Postgres stays, not MongoDB: double-booking is blocked by a Postgres constraint (C4), and all our SQL and tests are Postgres. For vector search we use the pgvector extension on Neon (VERIFY it is on the free plan), not a separate vector database. A self-run database in Docker is ruled out for now: Vercel can't run one, and a VM adds work we can't afford this week. Free limits to VERIFY: Neon storage and compute hours, Vercel function hours. Upgrade both once partners pay. Done on 2026-12-22: the Vercel project moved to the team's Catalyst account (same URL, deploy tested), and an empty backend project `catalyst-api` (region `sin1`, root `backend/`) was created there. Its env vars come from Render, copied by the member who owns Render. Moving the other service accounts is issue #69.
- **D7: job runner** for alerts and reminders. Proposed answer: a Cloudflare Worker Cron Trigger calling a tick endpoint (D-6). Write it as a Proposed ADR (VERIFY the Cron Trigger limits on the free plan).
- **Data residency (C11, rule 9).** ADR-0039 allowed Singapore hosting for Phase 2 only, and says to revisit it before any real phone calls. Moving the backend to Vercel `sin1` keeps the data in Singapore. There are two options:
  - (a) Keep Singapore, with a consent line, and get the agreement of the team lead and our mentor (E3).
  - (b) Move the database to an India region. Check whether Neon offers one (VERIFY).
  
  Either way, write it as a Proposed ADR. This is a **go-live blocker**.
- **The voice vendor** is decided by ADR-0040 (PR #79): Pipecat + Sarvam.
- **The voice server host (D3, `voice-stack.md` §7).** It must be always on and allow UDP for WebRTC, so Vercel can't run it. The host should be on the team's Catalyst account (#69), not one member's student credit. Write it as a Proposed ADR. V5 needs it.
- **Who owns each track.**

## Go-live blockers

No real patient call happens until every item here is done:

- **Outside work:** the number and forwarding (E1), Meta verification and templates (E2), the mentor's review (E3), and the clinic's checklist and baseline week (E4).
- **Code:**
  - the in-call safety guard with the suite at 100% (B2, B4);
  - our own voice stack switched on for the clinic (`voice-stack.md` V5–V8; ADR-0040);
  - Postgres RLS (D-7).
- **Decision:** data residency, with ADR-0039 revisited.
- **Checklist:** `context/go-live-checklist.md`, technical readiness complete.

## After this week (not in this plan)

The real number goes live, then the clinic's baseline week, then the one-week pilot. Then tick the MVP "done when" list in `mvp.md`.
