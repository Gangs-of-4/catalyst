"""Tool results the model must not miss when the caller talks over a running tool.

Pipecat cancels a running tool when the caller speaks and tells the model "CANCELLED". Ours runs in a
thread, so `book` still books: the model would call it failed, or book again. Here the work always
finishes, and the model is not asked for its next reply until the real result is in the conversation.
"""

import asyncio
from collections.abc import Awaitable, Callable

from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.sarvam.llm import SarvamLLMService

LATE_WAIT_S = 5.0  # longest the next reply is held for a tool that is still running
UNHEARD = "\n(The caller spoke while this ran, so they have not heard this result. Tell them.)"
STILL_RUNNING = (
    "STILL RUNNING. It may or may not have worked. Do not call it again and do not say it is done or"
    " failed. Say you are still checking."
)


class LateResults:
    def __init__(self, context: LLMContext, wait_s: float = LATE_WAIT_S):
        self._context, self._wait_s = context, wait_s
        self._jobs: dict[str, asyncio.Task[str]] = {}
        self._cut_off: set[str] = set()  # cancelled in Pipecat, still running or not yet told

    async def run(self, tool_call_id: str, work: Callable[[], Awaitable[str]]) -> str:
        """The result of `work`. If the caller interrupts, this is cancelled but `work` goes on."""
        job = self._jobs[tool_call_id] = asyncio.create_task(work())
        try:
            result = await asyncio.shield(job)
        except asyncio.CancelledError:
            self._cut_off.add(tool_call_id)
            raise
        del self._jobs[tool_call_id]
        return result

    async def running(self) -> None:
        """Wait for every tool that is still running."""
        if self._jobs:
            await asyncio.wait(self._jobs.values(), timeout=self._wait_s)

    async def settle(self) -> None:
        """Put the real results where Pipecat wrote "CANCELLED"."""
        cut_off = {i: self._jobs[i] for i in self._cut_off}
        if not cut_off:
            return
        await asyncio.wait(cut_off.values(), timeout=self._wait_s)
        for tool_call_id, job in cut_off.items():
            text = job.result() + UNHEARD if job.done() else STILL_RUNNING
            if await self._write(tool_call_id, text) and job.done():
                self._cut_off.discard(tool_call_id)
                self._jobs.pop(tool_call_id, None)

    async def _write(self, tool_call_id: str, text: str) -> bool:
        for _ in range(20):  # Pipecat writes "CANCELLED" a moment later, and would overwrite ours
            for m in self._context.get_messages():
                ours = isinstance(m, dict) and m.get("tool_call_id") == tool_call_id
                if ours and m["content"] != "IN_PROGRESS":
                    m["content"] = text
                    return True
            await asyncio.sleep(0.05)
        return False


class PatientLLM(SarvamLLMService):
    """The model, which waits for tools the caller talked over before it replies again."""

    late: LateResults | None = None

    async def process_frame(self, frame, direction):
        if self.late and isinstance(frame, LLMContextFrame):
            await self.late.settle()
        await super().process_frame(frame, direction)
