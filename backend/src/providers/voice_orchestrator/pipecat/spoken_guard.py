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
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from ....agents.voice_call import VoiceCall
from ....safety.guard import FALSE_CLAIM, MEDICAL, NOT_DONE, Verdict


class SpokenGuard(FrameProcessor):
    """Holds the model's words until a sentence is complete and checked. After a blocked sentence it
    does what contracts.md §2 says: advice goes to a human, a false confirmation back to the model,
    and to a human if the model repeats it."""

    def __init__(self, call: VoiceCall):
        super().__init__()
        self._call, self._guard = call, call.guard
        self._tool_called = self._corrected = False

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, (LLMFullResponseStartFrame, InterruptionFrame)):
            self._guard.start_reply()
        elif isinstance(frame, UserStartedSpeakingFrame):
            self._corrected = False
        elif isinstance(frame, FunctionCallsStartedFrame):
            # Cleared when the reply ends, not when one starts: this frame can overtake the others.
            self._tool_called = True
        elif isinstance(frame, LLMTextFrame):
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
            return
        await self.push_frame(frame, direction)

    async def _speak(self, text: str):
        if text:
            await self.push_frame(LLMTextFrame(text))

    async def _after_block(self, v: Verdict, tool_called: bool):
        if v.blocked == MEDICAL:
            await asyncio.to_thread(self._call.report_advice)
        elif v.blocked == FALSE_CLAIM and not tool_called:
            # With a tool running, its result makes the model speak again anyway.
            if not self._corrected:
                self._corrected = True
                note = {"role": "user", "content": self._call.correction(v.detail)}
                await self.push_frame(LLMMessagesAppendFrame(messages=[note], run_llm=True))
            elif await asyncio.to_thread(self._call.request_callback, v.detail):
                await self.push_frame(TTSSpeakFrame(NOT_DONE, append_to_context=True))
