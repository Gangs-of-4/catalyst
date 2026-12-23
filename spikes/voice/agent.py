"""The voice agent without Vapi: Pipecat runs the call; Sarvam hears, thinks and speaks; our own
prompt, tools and safety guard decide what is said. `talk.py` puts it in the browser and
`bench.py` calls it automatically."""

import asyncio
import os
import time

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import (
    ErrorFrame,
    FunctionCallResultProperties,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    MetricsFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
)
from pipecat.metrics.metrics import LLMUsageMetricsData, TTFBMetricsData, TTSUsageMetricsData
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.sarvam.llm import SarvamLLMService
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.turns.user_start import ExternalUserTurnStartStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from listen import PatientTurnStop, speakable
from shop import SARVAM_API_KEY, Clinic, Guard

# ₹, pay as you go, excluding GST. docs.sarvam.ai/api/getting-started/pricing, read 22 Dec 2026. VERIFY,
# above all the cached-token price: it is 40 times cheaper than the normal one.
# The model price is introductory until the end of 2026.
STT_PER_MIN, TTS_PER_1000 = 0.49, 2.00
LLM_IN, LLM_CACHED, LLM_OUT = 10 / 1e6, 0.25 / 1e6, 25 / 1e6
VOICE = "ritu_hi_medical"


class SafetyGuard(FrameProcessor):
    """Between the model and the voice: nothing is spoken before it is checked."""

    def __init__(self, stats):
        super().__init__()
        self.guard, self.stats = Guard(), stats

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, (LLMFullResponseStartFrame, InterruptionFrame)):
            self.guard.reset()
        elif isinstance(frame, LLMTextFrame):
            if out := self.guard.feed(frame.text):
                await self.push_frame(LLMTextFrame(out), direction)
            return
        elif isinstance(frame, LLMFullResponseEndFrame):
            if out := self.guard.flush():
                await self.push_frame(LLMTextFrame(out), direction)
        self.stats.guard_hits = self.guard.hits
        await self.push_frame(frame, direction)


class Stats(BaseObserver):
    """What the call used and how long each part took."""

    def __init__(self):
        super().__init__()
        self.started = time.time()
        self.tokens_in = self.tokens_cached = self.tokens_out = self.tts_chars = 0
        self.ttfb: dict[str, list[float]] = {"llm": [], "tts": []}
        self.heard: list[str] = []
        self.errors: list[str] = []
        self.guard_hits: list[str] = []
        self.tools_running = 0
        self.thinking = False
        self.tool_seconds: list[float] = []
        self._seen: set[int] = set()

    async def on_push_frame(self, data: FramePushed):
        f = data.frame
        if f.id in self._seen:
            return
        self._seen.add(f.id)
        if isinstance(f, LLMFullResponseStartFrame):
            self.thinking = True
        elif isinstance(f, LLMFullResponseEndFrame):
            self.thinking = False
        elif isinstance(f, ErrorFrame):
            self.errors.append(str(f.error)[:200])
        elif isinstance(f, TranscriptionFrame):
            self.heard.append(f.text)
        elif isinstance(f, MetricsFrame):
            for m in f.data:
                if isinstance(m, LLMUsageMetricsData):
                    self.tokens_in += m.value.prompt_tokens
                    self.tokens_out += m.value.completion_tokens
                    self.tokens_cached += m.value.cache_read_input_tokens or 0
                elif isinstance(m, TTSUsageMetricsData):
                    self.tts_chars += m.value
                elif isinstance(m, TTFBMetricsData) and m.value:
                    for k in self.ttfb:
                        if k.upper() in m.processor.upper():
                            self.ttfb[k].append(m.value)

    def cost(self, minutes: float) -> dict[str, float]:
        fresh = self.tokens_in - self.tokens_cached
        c = {
            "stt": minutes * STT_PER_MIN,
            "tts": self.tts_chars * TTS_PER_1000 / 1000,
            "llm": fresh * LLM_IN + self.tokens_cached * LLM_CACHED + self.tokens_out * LLM_OUT,
        }
        return c | {"total": sum(c.values())}


def build(transport_in, transport_out, clinic: Clinic, voice: str = VOICE):
    """(worker, stats, context) for one call."""
    stats = Stats()
    stt = SarvamRealtimeSTTService(
        api_key=SARVAM_API_KEY,
        endpointing="vad",
        sample_rate=16000,
        settings=SarvamRealtimeSTTService.Settings(
            model="saaras:v4",
            language="hi-IN",
            mode="transcribe",
            stream_type="fast",
            silence_duration_ms=int(
                os.environ.get("SILENCE_MS", "300")
            ),  # default 1000: the biggest part of the reply delay
        ),
    )
    llm = SarvamLLMService(
        api_key=SARVAM_API_KEY,
        settings=SarvamLLMService.Settings(
            model="sarvam-105b",
            reasoning_effort="none",
            temperature=0.3,
            max_tokens=500,
            system_instruction=clinic.system,
        ),
    )
    tts = SarvamTTSService(
        api_key=SARVAM_API_KEY,
        sample_rate=24000,
        stop_frame_timeout_s=8.0,  # default 3: a slower first sound was thrown away, leaving silence
        settings=SarvamTTSService.Settings(
            model="bulbul:v4-flash", voice=voice, language="hi-IN", min_buffer_size=30
        ),
    )
    tts.add_text_transformer(speakable)
    context = LLMContext(
        tools=ToolsSchema(
            standard_tools=[
                FunctionSchema(
                    name=f["name"],
                    description=f["description"],
                    properties=f["parameters"].get("properties", {}),
                    required=f["parameters"].get("required", []),
                )
                for f in clinic.schemas
            ]
        )
    )

    def exchange() -> tuple[str, str]:
        unanswered = []
        for m in reversed(context.messages):
            text = m.get("content") if isinstance(m, dict) else None
            if isinstance(text, str) and m.get("role") == "assistant" and text.strip():
                return text, " ".join(reversed(unanswered))
            if isinstance(text, str) and m.get("role") == "user":
                unanswered.append(text)
        return "", " ".join(reversed(unanswered))

    user, assistant = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            user_turn_strategies=UserTurnStrategies(
                start=[ExternalUserTurnStartStrategy()],
                stop=[PatientTurnStop(exchange, timeout=0.2, wait_for_transcript=True)],
            ),
            user_turn_stop_timeout=4.0,  # longer than HOLD_S
        ),
    )
    worker = PipelineWorker(
        Pipeline([transport_in, stt, user, llm, SafetyGuard(stats), tts, transport_out, assistant]),
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[stats],
        processor_unusable_policy=ProcessorUnusablePolicy.END,  # a dead voice ends the call, never hangs it
    )

    async def tool(params):
        if params.function_name == "end_call":
            await params.result_callback(
                "OK", properties=FunctionCallResultProperties(run_llm=False)
            )
            await worker.stop_when_done()
            return
        stats.tools_running += 1
        t = time.time()
        try:
            result = await asyncio.to_thread(
                clinic.run, params.function_name, dict(params.arguments or {})
            )
        finally:
            stats.tools_running -= 1
            stats.tool_seconds.append(time.time() - t)
        await params.result_callback(result)

    for f in clinic.schemas:
        llm.register_function(f["name"], tool)
    return worker, stats, context


async def greet(worker, clinic: Clinic):
    await worker.queue_frame(TTSSpeakFrame(clinic.greeting, append_to_context=True))
