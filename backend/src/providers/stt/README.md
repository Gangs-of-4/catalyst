# `backend/src/providers/stt/`

**Purpose.** `SpeechToText` interface. Empty today: Vapi brings its own, and our own stack uses Pipecat's Sarvam service directly (ADR-0040, `context/voice-stack.md` §3). Don't build here without a task.

**Capabilities served.** C2

**Contracts used.** `architecture.md` §8

**Must not.** Log audio or transcript text.
