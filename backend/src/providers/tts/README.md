# `backend/src/providers/tts/`

**Purpose.** `TextToSpeech` interface. Empty today: Vapi brings its own, and our own stack uses Pipecat's Sarvam service directly (ADR-0040, `context/voice-stack.md` §3). Don't build here without a task.

**Capabilities served.** C2

**Contracts used.** `architecture.md` §8

**Must not.** Log the text being spoken.
