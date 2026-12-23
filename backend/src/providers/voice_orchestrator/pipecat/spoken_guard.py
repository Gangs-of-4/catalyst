"""The safety guard's place in the pipeline: between the model and the voice."""

import asyncio
from collections.abc import Awaitable, Callable

from pipecat.frames.frames import (
    FunctionCallsStartedFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMTextFrame,
    TTSSpeakFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from ....agents.voice_call import EMPTY_REPLY, SAY_AGAIN, VoiceCall
from ....core.log import log
from ....safety.guard import ERROR, FALSE_CLAIM, MEDICAL, NOT_DONE, Verdict

NOT_ENDED = "NOT ENDED, the caller is still on the line. "
TELL_THEM = (
    "The caller has not heard that it is done. Tell them now, then say goodbye and end the call."
)


class SpokenGuard(FrameProcessor):
    """Holds the model's words until a sentence is complete and checked. After a blocked sentence it
    does what contracts.md §2 says: advice goes to a human, a false confirmation back to the model,
    and to a human if the model repeats it. A reply with no words and no tool is asked for again, so
    the caller is never left in silence."""

    def __init__(self, call: VoiceCall):
        super().__init__()
        self._call, self._guard = call, call.guard
        self._tool_called = self._corrected = self._spoke = self._asked_again = False
        self._caller_speaking = False
        self._replies = 0
        self._handled: asyncio.Task | None = None  # what follows the last blocked sentence
        # By tool call id: what the guard cut from the reply that made the call, known at its end.
        self._calls: list[str] = []
        self._cut: dict[str, asyncio.Future[Verdict | None]] = {}

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, (LLMFullResponseStartFrame, InterruptionFrame)):
            self._guard.start_reply()
            self._spoke = False
            self._replies += 1
        elif isinstance(frame, UserStartedSpeakingFrame):
            self._corrected = self._asked_again = False
            self._caller_speaking = True
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self._caller_speaking = False
        elif isinstance(frame, FunctionCallsStartedFrame):
            # Cleared when the reply ends, not when one starts: this frame can overtake the others.
            self._tool_called = True
            self._calls += [f.tool_call_id for f in frame.function_calls]
        elif isinstance(frame, LLMTextFrame):
            self._spoke = self._spoke or bool(frame.text.strip())
            await self._speak(self._guard.feed(frame.text))
            return
        elif isinstance(frame, LLMFullResponseEndFrame):
            await self._speak(self._guard.finish())
            await self.push_frame(frame, direction)
            stopped, tool_called = self._guard.stopped, self._tool_called
            self._tool_called = False
            if stopped:
                # In its own task: it writes to the database, and the call must not wait for that.
                self._handled = self.create_task(self._after_block(stopped, tool_called))
            elif not self._spoke and not tool_called:
                self.create_task(self._after_silence(self._replies))
            for tool_call_id in self._calls:
                if not (cut := self._cut_from(tool_call_id)).done():  # done: the caller spoke
                    cut.set_result(stopped)
            self._calls = []
            return
        await self.push_frame(frame, direction)

    def _cut_from(self, tool_call_id: str) -> "asyncio.Future[Verdict | None]":
        return self._cut.setdefault(tool_call_id, asyncio.get_running_loop().create_future())

    async def before_ending(
        self, tool_call_id: str, other_tools: Callable[[], Awaitable[None]]
    ) -> str:
        """Called when the model wants to hang up. "" if it may, else what to tell it.

        A blocked "booking ho gayi, dhanyavaad" must not be the last word: the model gets one chance
        to really do it, and if it says it again a person is asked to call back."""
        try:
            v = await asyncio.wait_for(self._cut_from(tool_call_id), 5)
        except TimeoutError:
            return ""
        if v and v.blocked == MEDICAL and self._handled:
            await asyncio.wait({self._handled}, timeout=5)  # the escalation, before the call closes
        if not v or v.blocked not in (FALSE_CLAIM, ERROR):
            return ""
        await other_tools()
        if v.blocked == FALSE_CLAIM and self._guard.proved(v.detail):
            return NOT_ENDED + TELL_THEM  # the tool ran in this same reply
        if not self._corrected:
            self._corrected = True
            return NOT_ENDED + self._call.correction(v.detail)
        try:
            if await asyncio.to_thread(self._call.request_callback, v.detail):
                await self.push_frame(TTSSpeakFrame(NOT_DONE, append_to_context=True))
        except Exception as e:  # the type only. The call still ends
            log.error("voice: no callback for call %s: %s", self._call.call_id, type(e).__name__)
        return ""

    async def _speak(self, text: str):
        if text:
            await self.push_frame(LLMTextFrame(text))

    async def _after_silence(self, reply: int):
        await asyncio.sleep(0.2)  # an interrupted reply also ends empty: let the caller go first
        if self._caller_speaking or reply != self._replies:
            return
        if self._asked_again:
            await self.push_frame(TTSSpeakFrame(SAY_AGAIN, append_to_context=True))
            return
        self._asked_again = True
        note = {"role": "user", "content": EMPTY_REPLY}
        await self.push_frame(LLMMessagesAppendFrame(messages=[note], run_llm=True))

    async def _after_block(self, v: Verdict, tool_called: bool):
        if v.blocked == MEDICAL:
            await asyncio.to_thread(self._call.report_advice)
        elif v.blocked in (FALSE_CLAIM, ERROR) and not tool_called:
            # With a tool running, its result makes the model speak again anyway.
            if not self._corrected:
                self._corrected = True
                note = {"role": "user", "content": self._call.correction(v.detail)}
                await self.push_frame(LLMMessagesAppendFrame(messages=[note], run_llm=True))
            elif await asyncio.to_thread(self._call.request_callback, v.detail):
                await self.push_frame(TTSSpeakFrame(NOT_DONE, append_to_context=True))
