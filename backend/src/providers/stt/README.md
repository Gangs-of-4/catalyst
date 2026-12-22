# `backend/src/providers/stt/`

**Purpose.** `SpeechToText` interface. Empty today: Vapi brings its own, and our own stack would use Pipecat's Sarvam service directly (`context/voice-stack.md` §3, to be settled with ADR-0040). Don't build here without a task.

**Capabilities served.** C2

**Contracts used.** `architecture.md` §8

**Must not.** Log audio or transcript text.
