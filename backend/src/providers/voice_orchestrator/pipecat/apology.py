"""The line a caller hears when Sarvam stops working mid-call (task V7, issue #86).

Sarvam can't speak it when it is down, so it is a recording, made once in the agent's own voice:

    cd backend && python -m src.providers.voice_orchestrator.pipecat.apology

That needs `SARVAM_API_KEY` and writes four files next to this file (24 kHz, mono, 16-bit), to be
committed: `apology_<kind>_<voice>.wav` for both voices and both kinds:
- `callback`: we have the caller's number, so a person will ring back;
- `retry`: we don't (a web call), so the caller is asked to try again later.

The words don't name a business type: the same recordings serve every template. No Pipecat here.
"""

import base64
import io
import sys
import wave
from pathlib import Path

import httpx

from ....core.config import env

RATE = 24000  # pipeline.RATE_OUT: the call's output rate
HERE = Path(__file__).parent
VOICES = {"female": "ritu_hi_medical", "male": "rahul_hi_conversational"}  # as pipeline.VOICES
# No gendered verb for the speaker, so one line of each kind serves both voices.
LINES = {
    "callback": "माफ़ कीजिए, अभी हमारी line में तकनीकी दिक्कत है। हमारी team आपको जल्दी call करेगी। धन्यवाद।",
    "retry": "माफ़ कीजिए, अभी हमारी line में तकनीकी दिक्कत है। कृपया थोड़ी देर बाद दोबारा call कीजिए। धन्यवाद।",
}
# Sarvam's REST text-to-speech. Field names from its docs, read 23 Dec 2026 (VERIFY on first run).
TTS_URL = "https://api.sarvam.ai/text-to-speech"


def path(voice: str, kind: str = "callback") -> Path:
    kind = kind if kind in LINES else "callback"
    return HERE / f"apology_{kind}_{voice if voice in VOICES else 'female'}.wav"


def load(voice: str, kind: str = "callback") -> bytes | None:
    """The recording as raw 16-bit mono PCM at the call's rate, or None if it's missing or isn't in
    that format (then the caller gets the callback without the spoken line)."""
    try:
        with wave.open(str(path(voice, kind)), "rb") as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, RATE):
                return None
            return w.readframes(w.getnframes()) or None
    except (FileNotFoundError, wave.Error, EOFError):
        return None


def ready() -> bool:
    """All four recordings are there and in the call's format."""
    return all(load(voice, kind) for voice in VOICES for kind in LINES)


def seconds(pcm: bytes) -> float:
    return len(pcm) / (2 * RATE)


def generate(voice: str, key: str, kind: str = "callback") -> bytes:
    """One recording from Sarvam, as WAV bytes in the call's format. Raises on any problem."""
    r = httpx.post(
        TTS_URL,
        headers={"api-subscription-key": key},
        json={
            "text": LINES[kind],
            "target_language_code": "hi-IN",
            "speaker": VOICES[voice],
            "model": "bulbul:v4-flash",
            "speech_sample_rate": RATE,
        },
        timeout=60,
    )
    if r.status_code >= 300:
        raise RuntimeError(f"Sarvam said HTTP {r.status_code}: {r.text[:300]}")
    audio = base64.b64decode(r.json()["audios"][0])
    with wave.open(io.BytesIO(audio), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, RATE):
            raise RuntimeError(
                f"Sarvam sent {w.getnchannels()} channel(s), {8 * w.getsampwidth()}-bit,"
                f" {w.getframerate()} Hz; the call needs mono 16-bit {RATE} Hz."
            )
    return audio


def main() -> int:
    key = env("SARVAM_API_KEY")
    if not key:
        print("Set SARVAM_API_KEY first (in .env, never in a file you commit).")
        return 1
    for kind in LINES:
        for voice in VOICES:
            path(voice, kind).write_bytes(generate(voice, key, kind))
            print(f"Wrote {path(voice, kind).name}: {seconds(load(voice, kind) or b''):.1f} s")
    print("Listen to all four, then commit them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
