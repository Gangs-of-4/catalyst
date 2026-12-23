# `backend/src/providers/voice_orchestrator/`

**Purpose.** Runs the call. Today: `vapi.py`, live for every business. Next: our own stack in `pipecat/` (ADR-0040). Design, settings and tasks: `context/voice-stack.md`.

**`pipecat/`: our own voice stack (ADR-0040), not live.** Pipecat runs the call; Sarvam hears, thinks and speaks. It is a second process next to the API and never runs on Vercel.

| File | What it does |
|---|---|
| `pipeline.py` | One call, with every setting we measured |
| `turns.py` | Waits when a mobile number is unfinished |
| `spoken_guard.py` | The safety guard, between the model and the voice |
| `late_results.py` | Finishes a tool the caller talked over, and tells the model its real result |
| `usage.py` | Cost, delays and errors of a call |
| `server.py`, `local.html` | The service, and a local page to try it. `/offer` takes the signed call token from `/start` (contracts.md §6.3); the local page's business-by-name works only with `VOICE_LOCAL=1` on SQLite |

It asks `agents/voice_call.py` for everything that isn't sound: prompt, tools, guard.

**Try it on your computer** (needs your own `SARVAM_API_KEY` in `.env`, costs about ₹1.3 a minute, and writes to your local database):

```bash
cd backend
pip install -r requirements-voice.txt
VOICE_LOCAL=1 python -m src.providers.voice_orchestrator.pipecat.server   # then open http://localhost:7861
```

PowerShell: `$env:VOICE_LOCAL=1; python -m src.providers.voice_orchestrator.pipecat.server`. Start the API once first, so the demo businesses exist. Make sure `DATABASE_URL` is empty: this must never run on the live database. Change a setting only after running the fake callers in `spikes/voice/`.

**Capabilities served.** C1, C2, C6 (failover message)

**Contracts used.** `architecture.md` §8; `contracts.md` §1 (the voice layer calls these tools)

**Must not.** Hold booking, knowledge or safety logic — the voice layer only talks (ADR-0032).
