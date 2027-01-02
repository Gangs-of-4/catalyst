# Architecture

Technical design for Catalyst. Read `CLAUDE.md` and `context/mvp.md` first. Interfaces and schemas are in `context/contracts.md`; decisions are in `context/decisions.md`.

> **Read §1 first.** It separates what runs today from what we are building next. The later sections describe the target; where today differs, they say so. Last checked against the code on 22 Dec 2026.

**Working on voice?** Read [`voice-stack.md`](voice-stack.md) too. It is the design, the task list and the known traps for replacing Vapi with our own stack.

**Tags:** every component is marked **[MVP]** (needed for the clinic pilot) or **[Post-MVP]** (designed for, not built now). Don't build Post-MVP pieces unless the team decides to (see `CLAUDE.md` working agreement).

---

## 1. System overview [MVP]

Our backend owns the brain; the voice stack only talks (ADR-0032). That holds today and in the target, which is why the voice stack can be replaced without touching booking, prompts or the desk.

### 1.1 Today (live)

```mermaid
flowchart LR
    Caller((Caller)) <-->|web call| Web[Web app: try page<br/>React, Vercel]
    Web <-->|audio| Vapi[Vapi<br/>Deepgram + GPT-4.1 mini + Azure voice]
    Vapi -->|"tool calls, end-of-call report"| API[Backend<br/>FastAPI on Vercel, Singapore]
    Web -->|"/api"| API
    API --> Mod[agents · booking · knowledge<br/>orders · safety · verticals]
    Mod --> DB[(Neon Postgres<br/>Singapore)]
    Owner((Owner)) --> Web
```

- **No phone number yet.** Every call is a web call (D2 / ADR-0030 open). Live transfer says "not available".
- **Voice is Vapi** (ADR-0029), one assistant per business. We push the prompt, voice and webhook URL to it when settings are saved.
- **Safety is the prompt plus a scan after the call.** There is no in-call guard yet, so **no real patient calls** (ADR-0035).
- **Tenant isolation is in app code** (`core/db.py` refuses an unscoped query). Postgres RLS is not on yet (ADR-0039).
- **WhatsApp** commands work with the Twilio sandbox, but it is not configured on the live backend.
- **No scheduled jobs.** `workers/` is empty: no reminders, repeating alerts or weekly summary.
- **Render** still runs as a rollback until the checks in issue #71 pass.

### 1.2 Target: our own voice stack

**Accepted (ADR-0040), not built yet.** Only the voice part changes.

```mermaid
flowchart LR
    Caller((Caller)) <-->|web call| Web[Web app]
    Phone((Phone caller)) -.->|"later, D2"| Voice
    Web <-->|WebRTC audio| Voice
    subgraph Voice[Voice service: always-on server]
        P[Pipecat runs the call<br/>Sarvam hears, thinks, speaks]
        G[Our safety guard<br/>checks every sentence]
    end
    Web -->|"/api"| API[Backend on Vercel]
    Voice --> Mod[agents · booking · knowledge<br/>safety · verticals<br/>same code]
    API --> Mod
    Mod --> DB[(Postgres)]
```

| Part | Today | Target | Changes? |
|---|---|---|---|
| Runs the call | Vapi | Pipecat, on our server | **Yes** |
| Speech to text | Deepgram, through Vapi | Sarvam | **Yes** |
| Language model | GPT-4.1 mini, through Vapi | Sarvam 105B | **Yes** |
| Text to speech | Azure, through Vapi | Sarvam | **Yes** |
| Safety | Scan after the call | Guard on every sentence, in the call | **Yes** |
| Prompt, tools, booking, knowledge | Our backend | The same code, imported by the voice service | No |
| API, web app, desk, database | Vercel, Neon | The same | No |

Both stacks run side by side during the change, chosen per business. **Vapi stays the default until task V8 in `voice-stack.md` is done.**

### 1.3 Who does what

- **Voice layer.** Audio, turn taking, interruptions and (later) transfer. It holds no business rule.
- **Backend** (Python 3.12 + FastAPI, `backend/src/`). Knowledge, schedule, orders, rules, safety, alerts and transcripts.
- **WhatsApp.** Its own module, with preview-and-confirm on every write (ADR-0034).
- **Web app** (`frontend/app/`). The desk, settings, sign-up, try page and admin, all on the same API.

---

## 2. Agent tools API and call flow [MVP]

The nine tools are `get_clinic_info`, `find_slots`, `book`, `reschedule`, `cancel`, `create_callback`, `escalate`, `transfer` and `log_call_outcome`. Their contracts are in `contracts.md` §1; §1.10 and §1.11 add `find_booking` and the wholesale tools. Handlers are in `backend/src/agents/tools.py`, and `tools.run()` is the only entry point.

**How they are called.** Today Vapi posts them to `/vapi/webhook/{public_id}` (`contracts.md` §1.10). Our own voice service will import and call `tools.run()` directly. The `/v1/tools/*` routes in `contracts.md` §1 are not built.

A typical booking call runs like this:

1. Disclose that the caller is talking to the automated assistant.
2. Understand the request.
3. Call `find_slots` and offer 2–3 options.
4. Read back the day, date, time and doctor.
5. Call `book`.
6. Confirm.
7. Call `log_call_outcome`.

**Failure path.** On any tool error or backend outage, take the caller's name and number and call `create_callback(urgent)`. If that also fails, play the platform's fallback message. The caller never hears dead air (C6).

---

## 3. Safety [MVP]

Two pieces, both in `backend/src/safety/`, both in code (not just prompt). **Neither is built yet.** Today there is `post_call.py`, which flags unsafe calls after they end, and red flags are handled by the prompt calling `escalate`.

1. **Guard layer.** Every LLM reply on a clinic call is checked before it is spoken.
   - Any diagnosis, medicine or dosage advice is blocked. The guard replaces it with a safe line and escalates as `grey_zone`.
   - There is one guard function, `safety/guard.py` (task V2 in `voice-stack.md`). Our own voice stack calls it in-process, between the model and the voice.
   - With a managed platform, it runs via our custom-LLM endpoint (`contracts.md` §2). VERIFY that the chosen platform supports it. A platform that can't is not acceptable for healthcare.
2. **Red-flag engine.** It matches caller turns against `verticals/<name>/escalation-rules.yaml`:
   - routine reasons book;
   - red flags and grey-zone calls escalate;
   - after hours, the agent gives the approved emergency instruction.

   This is ADR-0031 (Proposed); it replaces the old "any symptom escalates" rule.

**Global uncertainty rule.** If no approved answer exists, the agent says so, takes name and number, and logs a **callback**, not an escalation (C3).

**Safety suite.** 50+ scripted calls in `verticals/clinic/tests/` must pass at 100% before go-live and after every prompt or rule change. This is the M3 go-live gate.

---

## 4. Booking model [MVP]

The model is generic: resources, services, availability rules, blocks and bookings (ADR-0033). The schema is in `contracts.md` §3.

- Every booking has a `source`: `phone`, `whatsapp` or `walk_in`.
- A Postgres exclusion constraint on `(tenant_id, resource_id, time range)` makes overlapping active bookings impossible from any channel. *Today* this is a unique index on the slot start (`bookings_slot_lock`), which is enough while all slots have the same length (ADR-0035). When the owner changes the slot length, bookings already made keep theirs (`settings.slot_changes`), and a slot any of them overlaps is not offered.
- Cancelling or moving a booking frees the slot immediately.
- No table or column is named after a clinic-only concept.

---

## 5. Verticals are config [MVP]

A vertical is a folder, `verticals/<name>/`, containing:

| File | What it holds |
|---|---|
| `vertical.yaml` | labels such as "Doctor", booking rules, enabled WhatsApp commands, language defaults, alert settings |
| `agent-prompt.md` | the prompt, versioned |
| `escalation-rules.yaml` | the red-flag list, grey-zone handling and the after-hours instruction |
| `onboarding-questions.md` | questions to ask a new client |
| `seed-knowledge.yaml` | starting answers, approved before go-live |
| `tests/` | safety-suite scripts and fixtures |

`backend/src/verticals/` loads and validates this config, and nothing else. **Core code never branches on vertical.** The `demo_coaching` fixture in `backend/tests/fixtures/verticals/` must load without core changes (MVP done-criterion). To start a new vertical, copy `verticals/_template/`.

---

## 6. WhatsApp channel [MVP]

`backend/src/channels/whatsapp/` covers four things. Formats are in `contracts.md` §4–5.

- **Doctor commands.** Text → LLM extraction (Pydantic, fails closed) → preview → apply only on "Haan" → reply "live" (ADR-0017, ADR-0034). If the parser is unsure, it goes to manual handling by our team the same day.
- **Alerts.** Urgent escalation and callback alerts repeat to the backup chain until marked done.
- **Weekly summary** to the owner.
- **Patient reminders and opt-out** (STOP). These are service messages only.

Only numbers registered to the tenant (`whatsapp_senders`) can give commands. Messages are paid utility templates (D5).

---

## 7. Telephony [MVP]

The call path is: clinic number → conditional forward (busy / no answer / after hours) → pilot number → voice stack.

- **Transfers and failover go only to separate mobile numbers in the contact chain.** They never go back to the forwarding clinic number, because under conditional forwarding that number is busy or unanswered and the call would loop.
- Setup validation rejects a chain that contains a forwarding number.
- Pilot mode is missed and after-hours calls only.
- The number and provider are decided by D2 / ADR-0030 (Proposed) and spike S1.

`TelephonyProvider` sits behind `backend/src/providers/telephony/`. WebRTC stays available for dev and demos (ADR-0005).

---

## 8. Provider abstraction layer [MVP]

Every voice, STT, TTS, LLM and telephony vendor sits behind our own interface in `backend/src/providers/`. **No vendor SDK is imported outside that directory** (ADR-0014). Switching the voice stack never touches business logic.

```python
# Target interfaces. None of these base.py files exists yet: today voice_orchestrator/vapi.py and
# llm/groq.py are plain modules.

# backend/src/providers/voice_orchestrator/base.py
class VoiceOrchestrator(Protocol):
    async def start_session(self, call_handle: CallHandle, *, agent_config: AgentConfig) -> VoiceSession: ...
    async def end_session(self, session: VoiceSession) -> CallSummary: ...
    # concrete: managed platform (pilot, if ADR-0029 accepted), PipecatOrchestrator (long-term)

# backend/src/providers/telephony/base.py
class TelephonyProvider(Protocol):
    async def answer_inbound_call(self, call_sid: str) -> CallHandle: ...
    async def transfer(self, call_handle: CallHandle, destination: str, *, ring_seconds: int) -> TransferResult: ...
    async def end_call(self, call_handle: CallHandle) -> None: ...
    # place_outbound_call exists only behind the DLT gate [Post-MVP], §12

# backend/src/providers/stt/base.py
class SpeechToText(Protocol):
    async def transcribe_stream(self, audio: AsyncIterator[bytes], *, language: str) -> AsyncIterator[TranscriptChunk]: ...

# backend/src/providers/tts/base.py
class TextToSpeech(Protocol):
    async def synthesize_stream(self, text: str, *, language: str, voice: str) -> AsyncIterator[bytes]: ...

# backend/src/providers/llm/base.py
class LLMProvider(Protocol):
    async def complete(self, messages: list[Message], *, tools: list[Tool] | None = None) -> LLMResponse: ...
    async def embed(self, text: str) -> list[float]: ...
```

**STT and TTS on our own stack.** Pipecat already gives every speech vendor the same shape, so we don't build `SpeechToText` and `TextToSpeech` for it (ADR-0040, decision 3). Every implementation of an interface we do build passes a shared contract test.

---

## 9. Data, privacy and retention [MVP]

- **Minimum patient data:** name, phone, slot, and an optional non-clinical reason for the visit.
- **Multi-tenancy:** `tenant_id` plus RLS on every tenant table (ADR-0016). *Today* isolation is in app code only, under ADR-0039's Phase 2 exception; RLS is required before real patient calls.
- **No PII in logs.** Log IDs only.
- **Transcripts** live in our Postgres. **Recordings** are kept only after the caller has been told.
- **Deletion** requests are handled manually by ops in the MVP. Tooling for it is Phase 2 item 87.
- **Residency.** The rule is that personal data stays on India-region infra. *Today* the database and backend are in Singapore (ADR-0039's exception, to be revisited before real calls). Hosted STT, LLM and voice vendors may process it abroad, and the residency decision is open: see ADR-0029 and D3. The DPDP consent notice is reviewed with our mentor before go-live.

---

## 10. Scheduled jobs and health alerts [MVP]

The jobs are: reminders, the weekly summary, repeating urgent alerts, and ops health checks (forwarding broken, weekday silence, reminder failures). `backend/src/workers/` holds them. The scheduler is decided by D7 (Celery beat or something lighter).

---

## 11. Deployment and latency [MVP — voice server open]

**Where things run today**

| Part | Where | Deployed by |
|---|---|---|
| Web app | Vercel project `catalyst` (a second copy runs on Cloudflare Workers) | `deploy-frontend.yml`, `deploy-cloudflare.yml` |
| Backend | Vercel project `catalyst-api`, Singapore (`sin1`) | `deploy-backend.yml` |
| Database | Neon Postgres, Singapore, pooled URL | — |
| Voice | Vapi | — |

Every deploy runs from GitHub Actions after CI passes on `main`.

**What Vercel means for backend code.** The disk is read-only and an instance can stop after any response. So: no writing to `.env`, no background threads or timers, no state kept in memory between requests. After a deploy that changes prompts or tools, run `POST /api/admin/sync-agents` (`contracts.md` §6.2).

**The voice service needs a different host.** It holds a live connection for each call, so it runs on an always-on server, not on Vercel. The host is open: see `voice-stack.md` §7 and D3. ADR-0003 (one Oracle VM in India for everything) is still Accepted on paper, but nothing runs there.

**Latency.** The target is under about 1 s (C2). Neither stack meets it yet:

| | Median | p90 | How it was measured |
|---|---|---|---|
| Vapi | 1.48 s | 2.95 s | Vapi's own figure, 3 live calls |
| Our prototype | 1.57 s | 2.32 s | Caller's last sound to agent's first sound, 12 test calls |

---

## 12. Post-MVP components

These are designed for but not built for the pilot.

- **Outbound calls and SMS [Post-MVP].** This is everything that places a call or sends an SMS: item 44 reminder calls, lead follow-up.
  - It ships behind a **fail-closed TRAI DLT gate** (ADR-0019). The default with no confirmed registration record is block, never allow.
  - Separately enforced: the 9 AM–9 PM IST window, checked at dispatch time; DND scrub (`dnd_list`); and consent (`consent_records`).
  - The gate lives in `backend/src/compliance/`.
  - MVP WhatsApp reminders are *messages*, not calls, and are not part of this path. They still respect STOP and are service-only.
- **Cost tiers [Post-MVP].** `agent_configs.cost_tier` (`free`, `standard`, `premium`) resolves providers per tenant via a `ProviderFactory`. The pilot runs one configuration, so tiers beyond the pilot wait.
- **Separate inbound and outbound agent configs [Post-MVP]** (ADR-0018).
- **Observability [Post-MVP].** Langfuse (self-hosted) traces with per-call cost, Sentry and PostHog. In the MVP, rely on structured, PII-free logs and the `calls` table.
- **Call audio in Cloudflare R2 [Post-MVP]**, with a 30-day lifecycle and a 10 GB free ceiling (ADR-0012). R2 residency is open (ADR-0029).
- **Free-tier guardrails [Post-MVP, pilot-dependent].** This means 429 detection, a circuit breaker and failover to self-hosted STT. It matters only on the Pipecat + free-tier path.
- **Separate staging environment [Post-MVP].** For now there is one environment.

---

## See also

- `context/contracts.md`: tools API, schema, WhatsApp and alert formats.
- `context/decisions.md`: ADRs, Proposed ADRs, and D1–D7.
- `context/coding-rules.md`: how to implement all of this.
- `open-source/open-source.md`: licences and free-tier ceilings.
