"""One call as a Pipecat pipeline. Every number here was measured or cost us a failed call: read
`context/voice-stack.md` §5 before changing one, and run the fake patients before and after."""

import asyncio
import time
from dataclasses import dataclass, field

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import FunctionCallResultProperties, OutputAudioRawFrame, TTSSpeakFrame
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
from pipecat.utils.errors import ErrorCategory

from ....agents.listening import HOLD_S, speakable
from ....agents.tools import FAILOVER
from ....agents.voice_call import VoiceCall
from ....core.log import log
from . import apology, health
from .late_results import LATE_WAIT_S, LateResults, PatientLLM
from .spoken_guard import SpokenGuard
from .turns import PatientTurnStop, last_exchange
from .usage import Usage

RATE_IN, RATE_OUT = 16000, 24000
VOICES = {"female": "ritu_hi_medical", "male": "rahul_hi_conversational"}
TIME_UP = "माफ़ कीजिए, इस call का समय पूरा हो गया है। ज़रूरत हो तो दोबारा call कीजिए। धन्यवाद!"


@dataclass
class ApologyFrame(OutputAudioRawFrame):
    """The recorded apology. A caller talking over it must not cut it off (review on #97)."""

    interruptible: bool = field(default=False, init=False)


# An error in one of these categories means the part won't work again in this call.
GIVE_UP = {ErrorCategory.QUOTA, ErrorCategory.AUTHENTICATION, ErrorCategory.AUTHORIZATION}
# These can pass; the same part failing this often this quickly means it won't. A 429 on every
# request (a plan limit) counts too: otherwise the caller waits out the call cap (review on #97).
FLAKY = {
    ErrorCategory.SERVER,
    ErrorCategory.CONNECTIVITY,
    ErrorCategory.UNKNOWN,
    ErrorCategory.RATE_LIMIT,
}
FLAKY_LIMIT, FLAKY_WINDOW_S = 2, 20.0
# Errors from one part this close together are one failure: Pipecat reports a single refused
# reconnect of the ear as two errors about 10 ms apart (review on #97).
FLAKY_BURST_S = 1.0
# Sarvam can fail before the caller is connected (an empty account fails at once); sound sent then is
# lost. Connecting takes well under a second, or a few on a slow network.
CONNECT_WAIT_S = 10.0
_alerts: set[asyncio.Task] = set()  # alerts still being sent after their call ended


@dataclass
class RunningCall:
    call: VoiceCall
    worker: PipelineWorker
    usage: Usage
    context: LLMContext
    audio_out: FrameProcessor | None = None  # the transport's output: the apology goes straight in
    ended_reason: str = ""  # the first reason wins; Vapi's words, so the desk reads one vocabulary
    failing_over: bool = False
    # Set by the voice service once the caller can hear us. A new transport must set it too.
    connected: asyncio.Event = field(default_factory=asyncio.Event)
    _errors: dict = field(default_factory=dict)  # part -> when it failed, for FLAKY errors

    def gives_up(self, frame) -> bool:
        """Whether this error means the part is gone for this call: fatal, unusable, out of credit
        (402 isn't marked unusable by Pipecat, review on #97), or flaky twice within 20 s, where
        errors less than a second apart count as one."""
        processor = frame.processor
        if frame.fatal or (processor is not None and not processor.is_usable):
            return True
        category = getattr(frame, "category", None)
        if category in GIVE_UP:
            return True
        if processor is None:  # no part to blame: unrelated errors mustn't add up to a failover
            return False
        if category in FLAKY or category is None:
            now = time.monotonic()
            seen = [t for t in self._errors.get(id(processor), []) if now - t < FLAKY_WINDOW_S]
            if seen and now - seen[-1] < FLAKY_BURST_S:
                return False  # the same failure, reported twice
            seen.append(now)
            self._errors[id(processor)] = seen
            return len(seen) >= FLAKY_LIMIT
        return False

    def ended(self, reason: str) -> None:
        self.ended_reason = self.ended_reason or reason

    async def fail_over(self, what: str) -> None:
        """A Sarvam part stopped working: never leave the caller in silence (task V7, #86).

        The recorded apology goes straight to the output (Sarvam can't speak it now). With the
        caller's number, an urgent callback is logged and the recording says a person will ring
        back; without one (a web call), it asks them to try again later and no empty callback is
        made. The team is told without the caller waiting for it, and the call ends. Once.

        If the call is still connecting, the recording waits for it: played earlier, it is lost and
        the caller hears only silence before the hang-up."""
        if self.failing_over:
            return
        self.failing_over = True
        self.ended("voice-service-error")
        log.error("voice: call %s lost its %s, failing over", self.call.call_id, what)
        has_number = bool(getattr(self.call, "caller_phone", None))
        callback = (
            asyncio.create_task(asyncio.to_thread(self._callback, what)) if has_number else None
        )
        pcm = apology.load(self.call.voice, "callback" if has_number else "retry")
        heard = False
        if pcm and self.audio_out is not None:
            try:
                await asyncio.wait_for(self.connected.wait(), CONNECT_WAIT_S)
                await self.audio_out.queue_frame(ApologyFrame(pcm, RATE_OUT, 1))
                await asyncio.sleep(apology.seconds(pcm) + 0.5)
                heard = True
            except TimeoutError:
                log.error("voice: call %s never connected, no apology", self.call.call_id)
            except Exception as e:  # the type only. The callback still goes ahead
                log.error(
                    "voice: call %s apology not played: %s", self.call.call_id, type(e).__name__
                )
        elif not pcm:
            log.error("voice: no apology recording; run the apology script (#86)")
        logged = callback is not None
        if callback is not None:
            (saved,) = await asyncio.gather(callback, return_exceptions=True)
            if isinstance(saved, BaseException):  # the recording already promised a callback
                logged = False
                log.error(
                    "voice: call %s callback not saved: %s", self.call.call_id, type(saved).__name__
                )
                lost = asyncio.create_task(
                    asyncio.to_thread(
                        health.team_alert,
                        "callback_not_saved",
                        f"Catalyst voice: call {self.call.call_id} lost its {what}, and its urgent"
                        " callback could NOT be saved. Find the caller in the call log and ring back.",
                    )
                )
                _alerts.add(lost)
                lost.add_done_callback(_alerts.discard)
        # The team's alert can take seconds (WhatsApp): never keep the caller on the line for it.
        alert = asyncio.create_task(
            asyncio.to_thread(
                health.sarvam_failed, what, self.call.call_id, heard=heard, callback=logged
            )
        )
        _alerts.add(alert)
        alert.add_done_callback(_alerts.discard)
        await self.worker.cancel()

    def _callback(self, what: str) -> None:
        self.call.run_tool(
            f"{self.call.call_id}:service-down",
            "create_callback",
            {
                "reason": "failover",
                "urgent": True,
                "note": f"The voice service lost its {what} during this call. Please call back.",
            },
        )

    async def greet(self) -> None:
        if self.failing_over:  # the apology is what this caller hears
            return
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


def _part(processor) -> str:
    """Which part broke, in plain words for the team's alert."""
    name = type(processor).__name__ if processor is not None else ""
    for key, word in (
        ("STT", "ear (speech to text)"),
        ("LLM", "brain (language model)"),
        ("TTS", "voice (text to speech)"),
    ):
        if key in name:
            return word
    return "service"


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
        # A dead ear, brain or voice is ours to handle (`fail_over`): END would wait for speech that
        # will never come, and CANCEL would hang up in silence.
        processor_unusable_policy=ProcessorUnusablePolicy.CONTINUE,
    )

    running = RunningCall(call, worker, usage, context, audio_out=audio_out)

    @worker.event_handler("on_pipeline_error")
    async def failed(_worker, frame):
        if running.gives_up(frame):
            await running.fail_over(_part(frame.processor))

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
