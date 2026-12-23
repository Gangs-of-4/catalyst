"""One call as a Pipecat pipeline. Every number here was measured or cost us a failed call: read
`context/voice-stack.md` §5 before changing one, and run the fake patients before and after."""

import asyncio
import time
from dataclasses import dataclass

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import FunctionCallResultProperties, TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.services.sarvam.llm import SarvamLLMService
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.turns.user_start import ExternalUserTurnStartStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from ....agents.listening import HOLD_S, speakable
from ....agents.tools import FAILOVER
from ....agents.voice_call import VoiceCall
from ....core.log import log
from .late_results import LATE_WAIT_S, LateResults, PatientLLM
from .spoken_guard import SpokenGuard
from .turns import PatientTurnStop, last_exchange
from .usage import Usage

RATE_IN, RATE_OUT = 16000, 24000
VOICES = {"female": "ritu_hi_medical", "male": "rahul_hi_conversational"}
TIME_UP = "माफ़ कीजिए, इस call का समय पूरा हो गया है। ज़रूरत हो तो दोबारा call कीजिए। धन्यवाद!"


@dataclass
class RunningCall:
    call: VoiceCall
    worker: PipelineWorker
    usage: Usage
    context: LLMContext
    ended_reason: str = ""  # the first reason wins; Vapi's words, so the desk reads one vocabulary

    def ended(self, reason: str) -> None:
        self.ended_reason = self.ended_reason or reason

    async def greet(self) -> None:
        await self.worker.queue_frame(TTSSpeakFrame(self.call.greeting, append_to_context=True))

    async def end_after(self, seconds: float) -> None:
        """Say a goodbye and hang up once the call has run this long."""
        await asyncio.sleep(seconds)
        self.ended("exceeded-max-duration")
        await self.worker.queue_frame(TTSSpeakFrame(TIME_UP, append_to_context=True))
        await self.worker.stop_when_done()


def _hear(api_key: str) -> SarvamRealtimeSTTService:
    return SarvamRealtimeSTTService(
        api_key=api_key,
        endpointing="vad",
        sample_rate=RATE_IN,
        settings=SarvamRealtimeSTTService.Settings(
            model="saaras:v4",
            language="hi-IN",
            mode="transcribe",
            stream_type="fast",
            silence_duration_ms=300,  # default 1000: the biggest part of the reply delay
        ),
    )


def _think(api_key: str, system: str) -> PatientLLM:
    return PatientLLM(
        api_key=api_key,
        retry_on_timeout=True,  # a request that hangs is sent again, once
        retry_timeout_secs=5.0,
        settings=SarvamLLMService.Settings(
            model="sarvam-105b",
            reasoning_effort="none",  # the word "none": leaving it out means seconds of silence
            temperature=0.3,
            max_tokens=500,
            system_instruction=system,
        ),
    )


def _speak(api_key: str, voice: str) -> SarvamTTSService:
    tts = SarvamTTSService(
        api_key=api_key,
        sample_rate=RATE_OUT,
        stop_frame_timeout_s=8.0,  # default 3: a slower first sound was thrown away
        settings=SarvamTTSService.Settings(
            model="bulbul:v4-flash", voice=VOICES[voice], language="hi-IN", min_buffer_size=30
        ),
    )

    async def say_numbers(text: str, _type=None) -> str:
        return speakable(text)

    tts.add_text_transformer(say_numbers)
    return tts


def _schemas(call: VoiceCall) -> ToolsSchema:
    return ToolsSchema(
        standard_tools=[
            FunctionSchema(
                name=f["name"],
                description=f["description"],
                properties=f["parameters"].get("properties", {}),
                required=f["parameters"].get("required", []),
            )
            for f in call.schemas
        ]
    )


def build(
    call: VoiceCall, audio_in: FrameProcessor, audio_out: FrameProcessor, api_key: str
) -> RunningCall:
    usage = Usage()
    context = LLMContext(tools=_schemas(call))
    llm = _think(api_key, call.system)
    late = llm.late = LateResults(context, LATE_WAIT_S)
    guard = SpokenGuard(call)
    user, assistant = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            user_turn_strategies=UserTurnStrategies(
                start=[ExternalUserTurnStartStrategy()],
                stop=[
                    PatientTurnStop(
                        lambda: last_exchange(context), timeout=0.2, wait_for_transcript=True
                    )
                ],
            ),
            user_turn_stop_timeout=HOLD_S + 1.5,
        ),
    )
    worker = PipelineWorker(
        Pipeline(
            [
                audio_in,
                _hear(api_key),
                user,
                llm,
                guard,
                _speak(api_key, call.voice),
                audio_out,
                assistant,
            ]
        ),
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[usage],
        # A dead voice or ear hangs up at once: END waits for speech that will never come. Task V7
        # (#86) replaces this with a spoken apology.
        processor_unusable_policy=ProcessorUnusablePolicy.CANCEL,
    )

    running = RunningCall(call, worker, usage, context)

    @worker.event_handler("on_pipeline_error")
    async def failed(_worker, frame):
        if frame.processor and not frame.processor.is_usable:
            running.ended("voice-service-error")

    async def tool(params):
        if params.function_name == "end_call":
            if not_yet := await guard.before_ending(params.tool_call_id, late.running):
                await params.result_callback(not_yet)
                return
            await params.result_callback(
                "OK", properties=FunctionCallResultProperties(run_llm=False)
            )
            running.ended("assistant-ended-call")
            await worker.stop_when_done()
            return
        name, args = params.function_name, dict(params.arguments or {})

        async def work() -> str:
            usage.tools_running += 1
            began = time.monotonic()
            try:
                return await asyncio.to_thread(call.run_tool, params.tool_call_id, name, args)
            except Exception as e:  # the type only. The model must hear back, or nobody speaks
                log.error("voice: call %s tool failed: %s", call.call_id, type(e).__name__)
                return FAILOVER
            finally:
                usage.tools_running -= 1
                usage.tool_seconds.append(time.monotonic() - began)

        await params.result_callback(await late.run(params.tool_call_id, work))

    for f in call.schemas:
        llm.register_function(f["name"], tool)
    return running
