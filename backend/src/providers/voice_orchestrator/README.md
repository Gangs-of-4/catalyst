# `backend/src/providers/voice_orchestrator/`

**Purpose.** Runs the call. Today: `vapi.py`, live for every business. Proposed next: our own stack in `pipecat/` (ADR-0040). Design, settings and tasks: `context/voice-stack.md`.

**Capabilities served.** C1, C2, C6 (failover message)

**Contracts used.** `architecture.md` §8; `contracts.md` §1 (the voice layer calls these tools)

**Must not.** Hold booking, knowledge or safety logic — the voice layer only talks (ADR-0032).
