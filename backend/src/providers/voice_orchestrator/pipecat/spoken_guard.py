"""The safety guard's place in the pipeline: between the model and the voice."""

import asyncio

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
from ....safety.guard import ERROR, FALSE_CLAIM, MEDICAL, NOT_DONE, Verdict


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
                self.create_task(self._after_block(stopped, tool_called))
            elif not self._spoke and not tool_called:
                self.create_task(self._after_silence(self._replies))
            return
        await self.push_frame(frame, direction)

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
