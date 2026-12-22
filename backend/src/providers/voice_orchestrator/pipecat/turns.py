"""When the caller's turn is over."""

import asyncio
from collections.abc import Callable

from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.turns.user_stop import ExternalUserTurnStopStrategy

from ....agents.listening import HOLD_S, unfinished_number


def last_exchange(context: LLMContext) -> tuple[str, str]:
    """(the agent's last words, what the caller has said since)."""
    unanswered: list[str] = []
    for m in reversed(context.messages):
        text = m.get("content") if isinstance(m, dict) else None
        if not isinstance(text, str) or not text.strip():
            continue
        if m.get("role") == "assistant":
            return text, " ".join(reversed(unanswered))
        if m.get("role") == "user":
            unanswered.append(text)
    return "", " ".join(reversed(unanswered))


class PatientTurnStop(ExternalUserTurnStopStrategy):
    """Ends the caller's turn as usual, except in the middle of a mobile number: then it waits for
    the rest. If the caller goes on, the same turn continues and the agent stays quiet."""

    def __init__(self, exchange: Callable[[], tuple[str, str]], **kwargs):
        super().__init__(**kwargs)
        self._exchange, self._hold = exchange, None

    async def _drop_hold(self):
        if self._hold:
            task, self._hold = self._hold, None
            await self.cancel_task(task)

    async def _handle_user_started_speaking(self, **kwargs):
        await self._drop_hold()
        await super()._handle_user_started_speaking(**kwargs)

    async def _reset(self):
        # Not while the held turn is itself what is ending.
        if self._hold and self._hold is not asyncio.current_task():
            await self._drop_hold()
        await super()._reset()

    async def _report_user_turn_stopped(self):
        await self._drop_hold()
        asked, unanswered = self._exchange()
        if unfinished_number(f"{unanswered} {self._text}", asked):
            self._decided = True
            self._hold = self.create_task(self._wait_then_stop(), f"{self}::hold")
            return
        await super()._report_user_turn_stopped()

    async def _wait_then_stop(self):
        await asyncio.sleep(HOLD_S)
        self._hold = None
        await super()._report_user_turn_stopped()
