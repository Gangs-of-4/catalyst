"""The Pipecat side of our own voice stack. Skipped where requirements-voice.txt isn't installed;
CI runs it in the "Voice service" job. No network: no Sarvam call is ever made."""

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("pipecat")

from fastapi.testclient import TestClient  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    FunctionCallsStartedFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMTextFrame,
    TTSSpeakFrame,
    UserStartedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.frame_processor import FrameProcessor  # noqa: E402
from pipecat.services.sarvam.llm import SarvamLLMService  # noqa: E402
from pipecat.tests.utils import SleepFrame, run_test  # noqa: E402
from pipecat.transports.smallwebrtc import request_handler  # noqa: E402

from src.agents import tools  # noqa: E402
from src.agents.voice_call import EMPTY_REPLY, SAY_AGAIN, VoiceCall  # noqa: E402
from src.providers.voice_orchestrator.pipecat import server  # noqa: E402
from src.providers.voice_orchestrator.pipecat.pipeline import build  # noqa: E402
from src.providers.voice_orchestrator.pipecat.spoken_guard import SpokenGuard  # noqa: E402
from src.providers.voice_orchestrator.pipecat.turns import last_exchange  # noqa: E402
from src.safety.guard import HOLDING, NOT_DONE, SAFE_REPLY  # noqa: E402

CLAIM = "आपका appointment book हो गया है।"


@pytest.fixture
def call(conn):
    return VoiceCall("demo-clinic", call_id="own-1")


def reply(*pieces, tool=False):
    """The frames of one model reply, then a moment for what follows it."""
    started = [FunctionCallsStartedFrame(function_calls=[])] if tool else []
    text = [LLMTextFrame(p) for p in pieces]
    return [
        LLMFullResponseStartFrame(),
        *text,
        *started,
        LLMFullResponseEndFrame(),
        SleepFrame(0.4),
    ]


def through(call, *frames):
    async def go():
        down, _ = await run_test(SpokenGuard(call), frames_to_send=list(frames))
        return down

    return asyncio.run(go())


def spoken(frames):
    return "".join(f.text for f in frames if isinstance(f, LLMTextFrame)).strip()


def inbox(conn):
    q = "SELECT kind, reason FROM inbox WHERE tenant_id = ? ORDER BY id"
    return [tuple(r) for r in conn.execute(q, (conn.tid,)).fetchall()]


def test_safe_words_pass_and_advice_never_reaches_the_voice(call, conn):
    out = through(call, *reply("जी, समझ", " गई। आप para", "cetamol ले लीजिए। ठीक है।"))
    assert spoken(out) == "जी, समझ गई।" + SAFE_REPLY["female"]
    assert inbox(conn) == [("escalation", "grey_zone")]


def test_a_false_confirmation_goes_back_to_the_model(call, conn):
    out = through(call, *reply(CLAIM))
    assert spoken(out) == HOLDING["female"]
    (note,) = [f for f in out if isinstance(f, LLMMessagesAppendFrame)]
    assert note.run_llm and "book" in note.messages[0]["content"]
    assert inbox(conn) == []


def test_repeating_it_sends_a_person_and_says_so(call, conn):
    out = through(call, *reply(CLAIM), *reply(CLAIM))
    assert [f.text for f in out if isinstance(f, TTSSpeakFrame)] == [NOT_DONE]
    assert inbox(conn) == [("callback", "failover")]


def test_each_caller_turn_gets_a_fresh_correction(call, conn):
    out = through(call, *reply(CLAIM), UserStartedSpeakingFrame(), *reply(CLAIM))
    assert len([f for f in out if isinstance(f, LLMMessagesAppendFrame)]) == 2
    assert inbox(conn) == []


def test_a_sentence_that_could_not_be_checked_is_said_again(call, conn, monkeypatch):
    def broken(_sentence):
        raise ValueError

    monkeypatch.setattr(call.guard, "_check", broken)
    out = through(call, *reply("जी, बताइए।"))
    assert spoken(out) == HOLDING["female"]
    (note,) = [f for f in out if isinstance(f, LLMMessagesAppendFrame)]
    assert "could not be checked" in note.messages[0]["content"]


def test_no_correction_while_a_tool_is_already_running(call, conn):
    out = through(call, *reply(CLAIM, tool=True))
    assert spoken(out) == HOLDING["female"]
    assert not [f for f in out if isinstance(f, LLMMessagesAppendFrame)]


def test_a_true_confirmation_is_spoken(call, conn):
    who = {"name": "Test Caller", "phone": "9000000001", "date": "2026-10-28", "time": "17:00"}
    call.run_tool("t1", "book", who)
    assert spoken(through(call, *reply(CLAIM))) == CLAIM


def asked_again(frames):
    notes = [f.messages[0]["content"] for f in frames if isinstance(f, LLMMessagesAppendFrame)]
    return notes, [f.text for f in frames if isinstance(f, TTSSpeakFrame)]


def test_an_empty_reply_is_asked_for_again_then_the_caller_is(call, conn):
    assert asked_again(through(call, *reply())) == ([EMPTY_REPLY], [])
    assert asked_again(through(call, *reply(" "), *reply())) == ([EMPTY_REPLY], [SAY_AGAIN])


def test_a_reply_with_words_or_a_tool_is_not_empty(call, conn):
    assert asked_again(through(call, *reply("जी, बताइए।"))) == ([], [])
    assert asked_again(through(call, *reply(tool=True))) == ([], [])


def test_an_interrupted_reply_is_not_empty(call, conn):
    cut_off = [LLMFullResponseStartFrame(), LLMFullResponseEndFrame(), UserStartedSpeakingFrame()]
    assert asked_again(through(call, *cut_off, SleepFrame(0.4))) == ([], [])


def test_last_exchange_joins_everything_unanswered():
    c = LLMContext(
        messages=[
            {"role": "assistant", "content": "number बताइए"},
            {"role": "user", "content": "9 8 7"},
            {"role": "user", "content": "6 5"},
        ]
    )
    assert last_exchange(c) == ("number बताइए", "9 8 7 6 5")
    assert last_exchange(LLMContext()) == ("", "")


@pytest.mark.parametrize("business", ["demo-clinic", "demo-wholesale"])
def test_the_pipeline_builds_for_both_templates(conn, business):
    async def go():
        running = build(VoiceCall(business), FrameProcessor(), FrameProcessor(), "not-a-key")
        return len(running.context.tools.standard_tools), len(running.call.schemas)

    built, wanted = asyncio.run(go())
    assert built == wanted


def test_a_tool_that_breaks_still_answers_the_model(call, conn, monkeypatch):
    def broken(*_):
        raise RuntimeError("database is locked")

    answers = []

    async def go():
        registered = {}
        monkeypatch.setattr(
            SarvamLLMService, "register_function", lambda _s, name, f: registered.update({name: f})
        )
        build(call, FrameProcessor(), FrameProcessor(), "not-a-key")
        monkeypatch.setattr(call, "run_tool", broken)

        async def answer(result, **_):
            answers.append(result)

        await registered["book"](
            SimpleNamespace(
                function_name="book", tool_call_id="t1", arguments={}, result_callback=answer
            )
        )

    asyncio.run(go())
    assert answers == [tools.FAILOVER]


# --- the service ---


def ended_call(call, reason=""):
    return SimpleNamespace(
        call=call,
        context=LLMContext(messages=[{"role": "user", "content": "हेलो"}]),
        ended_reason=reason,
    )


def calls_saved(conn):
    q = "SELECT ended_reason FROM calls WHERE tenant_id = ? AND ended_at IS NOT NULL"
    return [r[0] for r in conn.execute(q, (conn.tid,)).fetchall()]


def test_a_call_that_never_connected_is_not_counted(call, conn):
    asyncio.run(server._save(ended_call(call)))
    assert calls_saved(conn) == []


def test_saving_is_tried_again_and_says_why_the_call_ended(call, conn, monkeypatch):
    call.start()
    real, tries = call.finish, []

    def fails_once(*args):
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("database is locked")
        return real(*args)

    monkeypatch.setattr(call, "finish", fails_once)
    asyncio.run(server._save(ended_call(call)))
    assert (len(tries), calls_saved(conn)) == (2, ["voice-service-error"])


def test_the_first_reason_a_call_ended_is_kept(conn):
    async def go():
        running = build(VoiceCall("demo-clinic"), FrameProcessor(), FrameProcessor(), "not-a-key")
        running.ended("assistant-ended-call")
        running.ended("customer-ended-call")
        return running.ended_reason

    assert asyncio.run(go()) == "assistant-ended-call"


OFFER = {"business": "demo-clinic", "sdp": "v=0", "type": "offer"}


@pytest.fixture
def client(monkeypatch):
    for name in ("VOICE_LOCAL", "SARVAM_API_KEY", "VOICE_MAX_CALLS"):
        monkeypatch.delenv(name, raising=False)
    return TestClient(server.app)


def test_no_calls_unless_local_is_switched_on(client):
    assert client.get("/healthz").json() == {
        "ok": True,
        "calls": 0,
        "sarvam": "ok",
        "credit": "unknown",
        "apology": "missing",  # the recordings aren't committed yet
    }
    assert client.post("/offer", json=OFFER).status_code == 403
    assert client.get("/").status_code == 404


def test_local_calls_never_touch_a_live_database(client, monkeypatch):
    monkeypatch.setenv("VOICE_LOCAL", "1")
    monkeypatch.setenv("SARVAM_API_KEY", "not-a-key")
    monkeypatch.setattr(server.db, "dialect", lambda: "postgres")
    r = client.post("/offer", json=OFFER)
    assert r.status_code == 503 and "SQLite" in r.json()["detail"]


def test_offers_arriving_together_cannot_pass_the_call_limit(conn, monkeypatch):
    monkeypatch.setenv("VOICE_LOCAL", "1")
    monkeypatch.setenv("SARVAM_API_KEY", "not-a-key")
    monkeypatch.setenv("VOICE_MAX_CALLS", "2")

    async def go():
        hold = asyncio.Event()

        async def slow_handshake(_request, _start):
            await hold.wait()
            return {"sdp": "v=0", "type": "answer"}

        monkeypatch.setattr(server._webrtc, "handle_web_request", slow_handshake)
        offers = [asyncio.create_task(server.offer(server.Offer(**OFFER))) for _ in range(6)]
        await asyncio.sleep(0.5)
        hold.set()
        return await asyncio.gather(*offers, return_exceptions=True)

    got = asyncio.run(go())
    assert sorted(getattr(r, "status_code", 200) for r in got) == [200, 200, 503, 503, 503, 503]
    assert server._connecting == 0, "a failed or finished offer gives its line back"


def test_pipecat_starts_the_call_before_it_answers_the_offer(monkeypatch):
    """`_connect` counts on this: the call is in `_calls` before the line it reserved is given back,
    however long starting takes. Fails if a Pipecat upgrade changes it."""

    class Connection:
        pc_id = "pc1"

        def __init__(self, **_):
            pass

        def event_handler(self, _name):
            return lambda f: f

        async def initialize(self, **_):
            pass

        def get_answer(self):
            return {"sdp": "v=0", "type": "answer", "pc_id": self.pc_id}

    monkeypatch.setattr(request_handler, "SmallWebRTCConnection", Connection)
    order = []

    async def start(_connection):
        await asyncio.sleep(0.05)
        order.append("started")

    async def go():
        ask = request_handler.SmallWebRTCRequest(sdp="v=0", type="offer")
        await request_handler.SmallWebRTCRequestHandler().handle_web_request(ask, start)
        order.append("answered")

    asyncio.run(go())
    assert order == ["started", "answered"]


def test_refusals_come_before_any_connection(client, conn, monkeypatch):
    monkeypatch.setenv("VOICE_LOCAL", "1")
    assert client.get("/").status_code == 200
    assert client.post("/offer", json=OFFER).status_code == 503  # no key
    monkeypatch.setenv("SARVAM_API_KEY", "not-a-key")
    assert client.post("/offer", json={**OFFER, "business": "nope"}).status_code == 404
    assert client.post("/offer", json={**OFFER, "type": "answer"}).status_code == 422
    monkeypatch.setenv("VOICE_MAX_CALLS", "0")
    assert client.post("/offer", json=OFFER).status_code == 503  # all lines busy
