# Our own voice stack: design and build guide

Read this before touching any voice code. It says what we are building instead of Vapi, where each piece goes, what we already measured, and the work split into tasks.

**Status: Accepted (ADR-0040, 22 Dec 2026).** The team agreed to remove Vapi. A laptop prototype works. **Vapi stays live for every business until task V8.** Tasks can start in the order §6 gives.

**Moves forward:** C2 (natural conversation), C5 (patient safety), C1 (phone line, later).

---

## 1. The idea in one picture

```mermaid
flowchart LR
    B[Browser<br/>try page] -->|"start: cap check"| API[Backend API<br/>Vercel]
    API -->|"signed call token + voice URL"| B
    B <-->|"WebRTC audio"| V

    subgraph V[Voice service: always-on server]
        direction LR
        STT[Sarvam<br/>speech to text] --> TURN[Turn taking<br/>ours] --> LLM[Sarvam<br/>language model] --> G[Safety guard<br/>ours] --> TTS[Sarvam<br/>text to speech]
        LLM <--> T[Agent tools<br/>ours, same code as today]
    end

    T --> DB[(Neon Postgres)]
    API --> DB
    P[Phone provider<br/>later, D2] -.-> V
```

- **Pipecat** (open source, Python) runs the call: it moves audio between the pieces and handles interruptions.
- **Sarvam** hears, thinks and speaks. It is a paid API. One key covers all three.
- **Everything that decides something is our code**: prompt, tools, booking, turn taking, safety guard.
- We drop Vapi, Deepgram, Azure voices and GPT-4.1 mini. We still depend on Sarvam, but each piece can be swapped alone.

### Why a separate server

A call is one open connection for minutes. Vercel functions stop after a time limit and can't hold WebRTC audio, so **the voice service can't run on Vercel**. The API, web app and database stay where they are.

---

## 2. What we measured (22 Dec 2026)

Fake patients, played by a script with real synthesised speech, phoned the prototype. They booked, changed their mind, rescheduled, cancelled, asked fees, pushed for medicine, reported an emergency and asked for staff. Two of them said the mobile number slowly.

| | Vapi (3 live calls) | Prototype (last run, 12 calls) |
|---|---|---|
| Calls with the right result | not tested this way | 12 of 12 |
| Reply delay, median | 1.48 s | 1.57 s |
| Reply delay, p90 / worst | 2.95 s / 3.84 s | 2.32 s / 3.94 s |
| Cost per minute | ₹6.54 | ₹1.29 |

Read these with care:

- The two delays are measured differently. Vapi reports its own; ours is from the caller's last sound to the agent's first sound.
- Vapi's figure is three calls, converted at ₹90 per dollar (VERIFY).
- Our cost is Sarvam only. The server, a phone line and GST are extra.
- An earlier run passed 19 of 20. The failure was a silent greeting, now fixed (§5, row 4).
- **Neither stack meets the MVP target of about 1 s (C2).** The largest part of our delay is waiting to be sure the caller has finished.
- **Not tested yet:** real callers, background noise, phone-quality audio, many calls at once, and the wholesale template.

---

## 3. Where the code goes

Vendor code stays inside `providers/` (ADR-0014). `scripts/check_provider_boundary.py` fails CI if `pipecat` or `sarvamai` is imported anywhere else.

| Path | What it holds | New? |
|---|---|---|
| `backend/src/providers/voice_orchestrator/pipecat/pipeline.py` | Builds the pipeline: Sarvam services, settings, tool registration | New |
| `backend/src/providers/voice_orchestrator/pipecat/turns.py` | Pipecat side of turn taking (waits for a full mobile number) | New |
| `backend/src/providers/voice_orchestrator/pipecat/server.py` | The voice service: `POST /offer`, `GET /healthz`, one pipeline per call | New |
| `backend/src/agents/listening.py` | Plain functions: "is this number unfinished?", "write this so it is spoken correctly". No vendor import, easy to test | New |
| `backend/src/safety/guard.py` | `check(sentence)`: the one in-call guard (`contracts.md` §2) | New |
| `backend/src/agents/tools.py` | The tools. `tools.run(ctx, name, args, allowed)` is the only entry point | Reuse as is |
| `backend/src/agents/tool_schemas.py` | Tool descriptions given to the model | Reuse as is |
| `backend/src/agents/prompt.py` | `prompt.build(conn, settings, template)` returns the prompt and greeting | Reuse as is |
| `backend/src/agents/calls.py` | Saves the finished call. Split `end_of_call` so it doesn't need Vapi's message format | Change |
| `backend/src/api/try_page.py` | Call caps, then returns which stack to use and a call token | Change |
| `frontend/app/src/lib/voice.ts` | The only browser file that knows the voice vendor. Same `startCall` and `CallEvents` for both stacks | Change |
| `backend/requirements-voice.txt` | Pipecat and its extras. **Never add these to `requirements.txt`**: that file is what Vercel installs | New |

**The voice service imports our backend code directly.** It is the same repo and the same Python, run as a second process with its own `DATABASE_URL`. It does not call our tools over HTTP. That removes a network hop on every tool call and keeps one implementation of booking. `contracts.md` §1 already keeps the tool logic separate from its transport.

**`SpeechToText` and `TextToSpeech`** (`architecture.md` §8) are not needed for this. Pipecat already gives every vendor the same shape, so changing one means changing one block in `pipeline.py`. ADR-0040 records this (decision 3).

---

## 4. A call, step by step

1. The browser asks for the microphone, then calls `POST /api/try/{public_id}/start`. The caps are checked exactly as today.
2. For a business on our stack, the reply also carries `{"stack": "own", "url": "…", "token": "…"}`. The token is signed, names the business and a new `call_id`, and expires in about a minute.
3. The browser sends its WebRTC offer and the token to the voice service. No valid token, no call. **The business comes from the token, never from the browser.**
4. The voice service loads the settings, builds the prompt and speaks the greeting.
5. On each turn: Sarvam hears → our turn rule decides whether the caller has finished → the model answers or calls a tool → the guard checks each sentence → Sarvam speaks.
6. Tools run in a worker thread with a **short-lived** database connection each. Don't hold one connection for the whole call.
7. After each tool, run `ctx.defer`. Those jobs send the urgent alerts to the doctor. Forgetting this means an emergency reaches nobody.
8. At hang-up, save the transcript, outcome and post-call safety scan to `calls`, so the desk works the same for both stacks.

**Which stack a business uses** is one setting, `voice_stack`: `vapi` (default) or `own`. Switching back is changing that value.

---

## 5. Settings and traps we already found

We hit each of these, or found it in the vendor's docs, while building the prototype. Keep them.

| # | Setting or rule | Why |
|---|---|---|
| 1 | Model `sarvam-105b` with `reasoning_effort="none"` | It thinks silently by default, for seconds. `None` does not switch it off; the string `"none"` does. Sarvam warns that tool calls can be skipped this way, so test tools after any change |
| 2 | Speech to text `saaras:v4`, `hi-IN`, `stream_type="fast"`, `silence_duration_ms=300` | The default waits 1000 ms after the caller stops. This is the biggest part of the reply delay |
| 3 | Wait up to 2.5 s when a mobile number is unfinished | At 300 ms the agent spoke after every digit when a real person said the number slowly. Count digits across the whole unanswered turn, not only the last piece |
| 4 | Text to speech `stop_frame_timeout_s=8.0` | Pipecat's default is 3 s. When the first sound came later than that, it was thrown away and the caller heard silence |
| 5 | Text to speech `bulbul:v4-flash`, `min_buffer_size=30`, voice `ritu_hi_medical` | v4 voices don't work with the v3 model, or the reverse. Pipecat's default model is v3 |
| 6 | Change "10-digit" to "दस digit" before speaking, and "108" to "एक सौ आठ" | Sarvam read "10-digit" as "one zero digit" |
| 7 | Put settings inside `settings=`, not as plain arguments | Pipecat ignores some of them otherwise, with only a warning in the log |
| 8 | Guard sits **between the model and the voice** and holds text until a sentence is complete | A check after the voice is too late |
| 9 | Import our config **after** Pipecat's runner in any local script | The runner loads the real `.env` over the process environment, which could point a test at live services |
| 10 | End the call with a spoken line if Sarvam fails | When the credit ran out, every call went silent. See V7 |

Versions used: Python 3.12, `pipecat-ai` 1.19.0 with the extras `sarvam`, `silero`, `webrtc` and `runner`. Pin the version. Pipecat renames things often, so check its docs rather than memory: <https://docs.pipecat.ai/llms.txt> and [Sarvam's production guide](https://docs.sarvam.ai/api/integration/pipecat-production-guide.md).

---

## 6. The work

One task, one PR. Each task has an issue with its owner. To swap a task, change the assignee there and the name here. Each PR says which capability it moves.

| # | Task | Done when | Needs | Owner |
|---|---|---|---|---|
| **V0** | **Decide.** Done, 22 Dec 2026 | ADR-0040 is Accepted | — | Team |
| **V1** | **Publish the prototype** in `spikes/voice/`: the agent, the fake-patient test and the browser page. It runs on a local SQLite file only | A teammate runs it from its README with their own key | — | Rahulj02195 (#80) |
| **V2** | **Safety guard** `safety/guard.py`. Start from `post_call.scan`. A blocked sentence becomes the safe line and an `escalate` with `grey_zone`. Also block **false confirmations** (see below). Write 50+ scripted safety cases, plus cases for false confirmations | Both suites are 100% in CI; no unsafe sentence and no false confirmation passes | — | Rahulj02195 (#81) |
| **V3** | **Move the pipeline** into `providers/voice_orchestrator/pipecat/`, with the rules in `agents/listening.py`. Add `requirements-voice.txt` | Boundary check passes; Vercel's install is unchanged; both templates talk locally | V0, V1 | Rahulj02195 (#82) |
| **V4** | **Save calls from our stack.** Split `calls.end_of_call`; keep `tool_calls` idempotent; run `ctx.defer` | A local call shows its transcript, outcome and safety flag on the desk; an emergency raises its alert; Vapi tests still pass | V3 | Rahulj02195 (#83) |
| **V5** | **Server.** Pick a host (§7), run the voice service with HTTPS, a health check and automatic restart. Deploy from GitHub Actions after CI, like the backend | A call works over mobile data, not only Wi-Fi; a merge deploys it | V3 | Ajit2908 (#84) |
| **V6** | **Connect the web app.** Call token, `voice_stack` setting, and the second stack inside `lib/voice.ts` | The demo clinic can switch between stacks with one setting; caps still hold | V4, V5 | Abhishek-Singh-2008 (#85) |
| **V7** | **Never go silent.** Low-credit and Sarvam-down alerts to the team; a spoken apology plus an urgent callback in the call; new calls fall back to Vapi while we still have it | Tested by using a bad key: the caller hears a line and the team gets an alert | V4, V6 | Abhishek-Singh-2008 (#86) |
| **V8** | **Prove it, then switch.** Pass the gate below, then 10 calls by real people on real phones with noise, then several calls at once. Demo first, then one partner, then all | Results written in `context/spikes.md` (S3); **Sarvam's data retention is set on the team's workspace before the first partner call** (it can't be applied backwards, §7); every business is on `own`; Vapi is kept for two quiet weeks, then removed | V2–V7 | Team (#87) |
| **V9** | **Phone number** through `TelephonyProvider`. Pipecat supports Exotel's audio stream (VERIFY). **We have no registered business**, and Plivo and Exotel ask for one (GST, Certificate of Incorporation or Udyam, VERIFY); Edesy may accept PAN and Aadhaar (VERIFY, no independent reviews found). Transfers go to contact-chain mobiles only | Spike S1 passes on our stack | D2, V8 | Coder-Vinay-Arc (#88) |

**False confirmations (part of V2).** The model can say "booking ho gayi" without calling `book`, and then the patient comes for a slot that doesn't exist. So the guard also needs to know what the tools did in this call.

- A sentence that says something was booked, moved, cancelled, ordered or passed to staff may be spoken only if the matching tool **succeeded** in this call. A tool that was called but returned an error doesn't count.
- If it didn't succeed, don't speak the sentence. Say a short holding line and make the model call the tool. If that fails too, say so honestly and call `create_callback`. This is not a medical `grey_zone` escalation.
- Don't block a true sentence: reading back an older booking that `find_booking` returned, or asking "book kar doon?".
- This changes the guard's input in `contracts.md` §2 from the reply alone to the reply plus the call's tool results. The V2 PR updates the contract and says so.

**The gate for V8.** The switch changes the agent's brain (GPT-4.1 mini to `sarvam-105b`), not only its voice. Twelve test calls are not enough for that. Before any business moves, all three must be measured on `sarvam-105b` with the settings in §5:

1. The full fake-patient suite passes.
2. The V2 safety and false-confirmation cases pass at 100%.
3. The **tool-call success rate** is measured: of the turns that needed a tool, how many called the right one with the right details. Run the same turns on GPT-4.1 mini to compare. The team agrees the pass mark before the run (open).

If it fails, change only the language model and keep Sarvam for speech.

**Start with V1 and V2.** They don't depend on each other. V2 also helps Vapi calls today, through the shared phrase list in the check after each call. Don't build the guard into live Vapi calls: real patient calls wait for our own stack (V8).

---

## 7. Open questions

Don't settle these in code. Write a Proposed ADR or ask the team.

- **Host.** It must be always on, and must allow UDP for WebRTC. The live host must be on the team's Catalyst account (issue #69). Azure for Students gives $100 for 12 months with no card, but it is one subscription per student and can't be transferred, so use it **for testing V5 only**. Whether it allows commercial use, and an India region, is not confirmed (VERIFY). Google Cloud and Oracle need a card. How many calls one server can hold is not measured.
- **TURN server.** Many mobile networks block direct WebRTC. Without TURN those calls connect with no sound. V5 must choose one.
- **STUN is settled:** the voice service asks a STUN server for its public address (`VOICE_STUN_URL`, default Cloudflare's), because a cloud server sees only its private one. STUN doesn't replace TURN.
- **Where the audio goes.** Sarvam is an Indian company, but where it processes and stores our data is not confirmed (VERIFY; ADR-0029, D3). **Sarvam keeps data forever until the workspace owner sets a retention period** (Settings → Workspace → Data policy). Set it before any partner uses this.
- **Whose account.** The prototype used a member's own key. Live use needs a key on the team's account (issue #69).
- **Limits.** Pay-as-you-go allows 60 model requests a minute. At about 8 a minute per call, that is roughly 7 calls at once (estimate).
- **Price.** The model's price is introductory until the end of 2026. It is about ₹0.01 of the ₹1.29, so even a large rise matters little.

---

## 8. How this fits the other plans

- **PR #70 (pilot-ready week)** now follows this design. It keeps A1 (test calls), A2 (the Vapi stall, while Vapi is live), A5 (prompt), B1 (safety suite) and C-3 (failover), and its B2 is V2. Whichever PR merges second must check that `CLAUDE.md` gives agents one instruction, not two.
- **Issue #71, Part B** puts Sarvam's voice inside Vapi. This design replaces it.
- **ADR-0029** (Vapi) is the interim stack. It becomes Superseded when V8 is done.

---

## 9. Rules for coding agents

1. Read `CLAUDE.md`, this file, then the README of the module you are changing.
2. Take **one** task from §6. If it needs another task that isn't merged, stop and say so.
3. Don't touch the Vapi path, except where a task says so. It is live.
4. Don't add a second copy of the prompt, the tools, booking or the guard. Import ours.
5. Never test against the live database, or with real names and numbers. Use SQLite and invented data.
6. Never log what a caller said, their name or their number. Pipecat's debug log prints transcripts, so keep it off on the server.
7. No keys in code, chat, PRs or logs. New variable names go in `.env.example`, without values.
8. Don't change a value in §5 without running the fake-patient suite before and after, and putting both results in the PR.
9. If something here is wrong or out of date, fix this file in the same PR.
