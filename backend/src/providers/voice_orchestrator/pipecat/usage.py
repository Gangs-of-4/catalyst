"""What a call used, how long each part took, and what went wrong. Numbers only: no words said."""

import time

from pipecat.frames.frames import (
    ErrorFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    MetricsFrame,
)
from pipecat.metrics.metrics import LLMUsageMetricsData, TTFBMetricsData, TTSUsageMetricsData
from pipecat.observers.base_observer import BaseObserver, FramePushed

# ₹, pay as you go, excluding GST. docs.sarvam.ai/api/getting-started/pricing, read 22 Dec 2026.
# The model price is introductory until the end of 2026 (VERIFY after that).
STT_PER_MIN, TTS_PER_1000 = 0.49, 2.00
LLM_IN, LLM_CACHED, LLM_OUT = 10 / 1e6, 0.25 / 1e6, 25 / 1e6


class Usage(BaseObserver):
    def __init__(self):
        super().__init__()
        self.started = time.monotonic()
        self.tokens_in = self.tokens_cached = self.tokens_out = self.tts_chars = 0
        self.first_byte: dict[str, list[float]] = {"llm": [], "tts": []}
        self.errors: list[str] = []
        self.tools_running = 0
        self.tool_seconds: list[float] = []
        self.thinking = False
        self._seen: set[int] = set()

    async def on_push_frame(self, data: FramePushed):
        f = data.frame
        if f.id in self._seen:  # the same frame is reported at every step of the pipeline
            return
        self._seen.add(f.id)
        if isinstance(f, LLMFullResponseStartFrame):
            self.thinking = True
        elif isinstance(f, LLMFullResponseEndFrame):
            self.thinking = False
        elif isinstance(f, ErrorFrame):
            self.errors.append(str(f.error)[:200])
        elif isinstance(f, MetricsFrame):
            for m in f.data:
                self._metric(m)

    def _metric(self, m):
        if isinstance(m, LLMUsageMetricsData):
            self.tokens_in += m.value.prompt_tokens
            self.tokens_out += m.value.completion_tokens
            self.tokens_cached += m.value.cache_read_input_tokens or 0
        elif isinstance(m, TTSUsageMetricsData):
            self.tts_chars += m.value
        elif isinstance(m, TTFBMetricsData) and m.value:
            for part, seen in self.first_byte.items():
                if part.upper() in m.processor.upper():
                    seen.append(m.value)

    @property
    def minutes(self) -> float:
        return (time.monotonic() - self.started) / 60

    def cost(self, minutes: float | None = None) -> dict[str, float]:
        """₹ for this call so far, by part."""
        fresh = self.tokens_in - self.tokens_cached
        parts = {
            "stt": (self.minutes if minutes is None else minutes) * STT_PER_MIN,
            "tts": self.tts_chars * TTS_PER_1000 / 1000,
            "llm": fresh * LLM_IN + self.tokens_cached * LLM_CACHED + self.tokens_out * LLM_OUT,
        }
        return parts | {"total": sum(parts.values())}
