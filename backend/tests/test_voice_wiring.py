"""Whole pipeline, scripted model: real Pipecat, our tools, guard and database. The model, the ears
and the voice are fakes, so there is no network. Skipped where Pipecat isn't installed."""

import asyncio
import time

import pytest

pytest.importorskip("pipecat")

from pipecat.frames.frames import (  # noqa: E402
    FunctionCallsStartedFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMTextFrame,
    TTSSpeakFrame,
)
from pipecat.processors.frame_processor import FrameProcessor  # noqa: E402
from pipecat.services.llm_service import FunctionCallFromLLM  # noqa: E402
from pipecat.tests.utils import run_test  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402

from src.agents.voice_call import VoiceCall  # noqa: E402
from src.providers.voice_orchestrator.pipecat import pipeline  # noqa: E402
from src.providers.voice_orchestrator.pipecat.late_results import (  # noqa: E402
    STILL_RUNNING,
    UNHEARD,
    PatientLLM,
)
from src.providers.voice_orchestrator.pipecat.spoken_guard import SpokenGuard  # noqa: E402
from src.safety.guard import HOLDING, NOT_DONE  # noqa: E402

CLAIM = "आपका appointment book हो गया है। धन्यवाद!"
BOOK = {"name": "Test Caller", "phone": "9000000001", "date": "2026-10-28", "time": "17:00"}


class Pass(FrameProcessor):
    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


class Voice(Pass):
    """Keeps what would be spoken."""

    def __init__(self):
        super().__init__()
        self.said = []

    async def process_frame(self, frame, direction):
        if isinstance(frame, LLMTextFrame | TTSSpeakFrame):
            self.said.append(frame.text.strip())
        await super().process_frame(frame, direction)


class Script(PatientLLM):
    """Gives the next scripted reply, and keeps what the tools had answered by then."""

    def __init__(self, replies):
        super().__init__(api_key="not-a-key", settings=PatientLLM.Settings(model="sarvam-105b"))
        self.replies, self.saw = list(replies), []

    async def _process_context(self, context):
        tools = [m["content"] for m in context.get_messages() if m["role"] == "tool"]
        self.saw.append(tools)
        text, names = self.replies.pop(0) if self.replies else ("", [])
        if text:
            await self.push_frame(LLMTextFrame(text))
        await self.run_function_calls(
            [
                FunctionCallFromLLM(
                    function_name=n,
                    tool_call_id=f"{len(self.saw)}-{n}",
                    arguments=BOOK if n == "book" else {},
                    context=context,
                )
                for n in names
            ]
        )


def phone(monkeypatch, call, replies, act):
    """Run one call; `act(running, llm)` plays the caller. Returns the model, what was said, and
    whether the agent hung up by itself."""
    llm, voice = Script(replies), Voice()
    monkeypatch.setattr(pipeline, "_hear", lambda *_: Pass())
    monkeypatch.setattr(pipeline, "_speak", lambda *_: voice)
    monkeypatch.setattr(pipeline, "_think", lambda *_: llm)

    async def go():
        running = pipeline.build(call, Pass(), Pass(), "not-a-key")
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(running.worker)
        task = asyncio.create_task(runner.run())
        await asyncio.sleep(0.2)
        await act(running, llm)
        hung_up = task.done()
        if not hung_up:
            await running.worker.cancel()
        await asyncio.wait_for(task, 10)
        return hung_up

    return llm, voice.said, asyncio.run(go())


async def says(running, text="हाँ जी"):
    note = {"role": "user", "content": text}
    await running.worker.queue_frame(LLMMessagesAppendFrame(messages=[note], run_llm=True))


async def until(done, limit=5.0):
    began = time.monotonic()
    while not done() and time.monotonic() - began < limit:
        await asyncio.sleep(0.02)


@pytest.fixture
def call(conn):
    return VoiceCall("demo-clinic", call_id="own-1")


@pytest.fixture
def slow_tool(call, monkeypatch):
    real = call.run_tool

    def slow(*args):
        time.sleep(0.6)
        return real(*args)

    monkeypatch.setattr(call, "run_tool", slow)


def booked(conn):
    q = "SELECT COUNT(*) FROM bookings WHERE tenant_id = ? AND phone LIKE ?"
    return conn.execute(q, (conn.tid, "%9000000001")).fetchone()[0]


def callbacks(conn):
    q = "SELECT COUNT(*) FROM inbox WHERE tenant_id = ? AND kind = 'callback'"
    return conn.execute(q, (conn.tid,)).fetchone()[0]


async def talk_over_the_tool(running, llm):
    await says(running)
    await until(lambda: running.usage.tools_running)
    await running.worker.queue_frame(InterruptionFrame())
    await asyncio.sleep(0.1)
    await says(running, "और fees कितनी है?")
    await until(lambda: len(llm.saw) == 2)


def test_a_tool_the_caller_talked_over_still_reports(call, conn, slow_tool, monkeypatch):
    replies = [("", ["book"]), ("जी, booking हो गई है।", [])]
    llm, said, _ = phone(monkeypatch, call, replies, talk_over_the_tool)
    (seen,) = llm.saw[1]
    assert seen.startswith("BOOKED") and seen.endswith(UNHEARD)
    assert booked(conn) == 1
    assert HOLDING["female"] not in said, "the guard knows about it too"


def test_a_tool_that_takes_too_long_is_not_called_failed(call, conn, slow_tool, monkeypatch):
    monkeypatch.setattr("src.providers.voice_orchestrator.pipecat.pipeline.LATE_WAIT_S", 0.1)

    async def act(running, llm):
        await talk_over_the_tool(running, llm)
        await until(lambda: not running.usage.tools_running)
        await says(running)
        await until(lambda: len(llm.saw) == 3)

    llm, _, _ = phone(monkeypatch, call, [("", ["book"]), ("जी।", []), ("जी।", [])], act)
    assert llm.saw[1] == [STILL_RUNNING]
    assert llm.saw[2][0].startswith("BOOKED"), "the real result replaces it"


async def one_turn(running, llm):
    await says(running)
    await until(running.worker.has_finished, 8)
    await asyncio.sleep(0.1)


def test_a_false_booking_and_goodbye_does_not_end_the_call(call, conn, monkeypatch):
    replies = [(CLAIM, ["end_call"]), ("", ["book"]), (CLAIM, ["end_call"])]
    llm, said, hung_up = phone(monkeypatch, call, replies, one_turn)
    assert "NOT ENDED" in llm.saw[1][0] and "call book now" in llm.saw[1][0]
    assert said[0] == HOLDING["female"] and "book हो गया" in " ".join(said[1:])
    assert (booked(conn), callbacks(conn), hung_up) == (1, 0, True)


def test_repeating_it_calls_a_person_then_ends(call, conn, monkeypatch):
    replies = [(CLAIM, ["end_call"]), (CLAIM, ["end_call"])]
    _, said, hung_up = phone(monkeypatch, call, replies, one_turn)
    assert said[-1] == NOT_DONE
    assert (booked(conn), callbacks(conn), hung_up) == (0, 1, True)


def test_booking_and_goodbye_in_one_reply_is_told_before_the_call_ends(
    call, conn, slow_tool, monkeypatch
):
    replies = [(CLAIM, ["book", "end_call"]), (CLAIM, ["end_call"])]
    llm, said, hung_up = phone(monkeypatch, call, replies, one_turn)
    assert "has not heard that it is done" in llm.saw[1][1]
    assert "book हो गया" in " ".join(said)
    assert (booked(conn), callbacks(conn), hung_up) == (1, 0, True)


def test_talking_over_the_goodbye_check_breaks_nothing(call, conn):
    async def go():
        guard = SpokenGuard(call)
        waiting = asyncio.create_task(guard.before_ending("t1", None))
        await asyncio.sleep(0)
        waiting.cancel()  # what Pipecat does to a running tool when the caller speaks
        ending = [FunctionCallFromLLM("end_call", "t1", {}, None)]
        frames = [
            LLMFullResponseStartFrame(),
            FunctionCallsStartedFrame(function_calls=ending),
            LLMFullResponseEndFrame(),
            LLMFullResponseStartFrame(),
            LLMTextFrame("जी, बताइए।"),
            LLMFullResponseEndFrame(),
        ]
        down, _ = await run_test(guard, frames_to_send=frames)
        return [f.text for f in down if isinstance(f, LLMTextFrame)]

    assert asyncio.run(go()) == ["जी, बताइए।"]


def test_an_ordinary_goodbye_ends_the_call(call, conn, monkeypatch):
    llm, said, hung_up = phone(monkeypatch, call, [("धन्यवाद!", ["end_call"])], one_turn)
    assert (said, hung_up, len(llm.saw)) == (["धन्यवाद!"], True, 1)
