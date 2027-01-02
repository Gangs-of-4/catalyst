"""Issue #86 (V7): when Sarvam stops working mid-call, the caller hears the recorded apology, a person
is asked to call back, the team is told, and the call ends. Skipped where requirements-voice.txt
isn't installed; CI runs it in the "Voice service" job. No Sarvam call is made."""

import asyncio
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("pipecat")

from pipecat.frames.frames import ErrorFrame, OutputAudioRawFrame, StartFrame  # noqa: E402
from pipecat.pipeline.worker import ProcessorUnusablePolicy  # noqa: E402
from pipecat.processors.frame_processor import FrameProcessor  # noqa: E402
from pipecat.utils.errors import ErrorCategory  # noqa: E402

from src.agents.voice_call import VoiceCall  # noqa: E402
from src.providers.voice_orchestrator.pipecat import apology, health, server  # noqa: E402
from src.providers.voice_orchestrator.pipecat import pipeline as pl  # noqa: E402


class Out(FrameProcessor):
    """Stands in for the transport's output: records what it was asked to play."""

    def __init__(self):
        super().__init__()
        self.played = []

    async def queue_frame(self, frame, direction=None, callback=None):
        self.played.append(frame)


class Worker:
    def __init__(self):
        self.cancelled = 0

    async def cancel(self, **_):
        self.cancelled += 1


class Call:
    voice = "female"
    call_id = "own-test"

    def __init__(self, caller_phone="+919876543210"):
        self.caller_phone = caller_phone
        self.tools = []

    def run_tool(self, tool_call_id, name, args):
        self.tools.append((tool_call_id, name, args))
        return "Callback logged."


@pytest.fixture
def failing(monkeypatch):
    monkeypatch.setattr(health, "_last_failure", 0.0)
    health._last_alert.clear()
    monkeypatch.setattr(apology, "seconds", lambda pcm: 0.0)  # don't wait out the recording
    call, worker, out = Call(), Worker(), Out()
    running = pl.RunningCall(call, worker, SimpleNamespace(), SimpleNamespace(), audio_out=out)
    running.connected.set()
    return running, call, worker, out


def test_the_caller_hears_the_apology_and_a_person_calls_back(failing, monkeypatch):
    running, call, worker, out = failing
    kinds = []
    monkeypatch.setattr(
        apology, "load", lambda voice, kind: kinds.append(kind) or b"\x00\x01" * 2400
    )

    async def go():
        await running.fail_over("voice (text to speech)")
        await asyncio.gather(
            *pl._alerts
        )  # sent in the background: let it land before the loop ends

    asyncio.run(go())
    (frame,) = out.played
    assert isinstance(frame, OutputAudioRawFrame) and frame.sample_rate == pl.RATE_OUT
    assert frame.interruptible is False  # the caller talking over it can't cut it off
    assert kinds == ["callback"]
    ((tool_call_id, name, args),) = call.tools
    assert name == "create_callback" and args["urgent"] and args["reason"] == "failover"
    assert tool_call_id == "own-test:service-down"  # retried, it changes nothing
    assert running.ended_reason == "voice-service-error"
    assert worker.cancelled == 1
    assert health.status() == "failing"


def test_without_a_recording_the_callback_still_happens(failing, monkeypatch):
    running, call, worker, out = failing
    monkeypatch.setattr(apology, "load", lambda voice, kind: None)
    asyncio.run(running.fail_over("ear (speech to text)"))
    assert out.played == [] and len(call.tools) == 1 and worker.cancelled == 1


def test_it_fails_over_once(failing, monkeypatch):
    running, call, worker, _ = failing
    monkeypatch.setattr(apology, "load", lambda voice, kind: None)

    async def twice():
        await asyncio.gather(running.fail_over("voice"), running.fail_over("ear"))

    asyncio.run(twice())
    assert len(call.tools) == 1 and worker.cancelled == 1


def test_a_failed_callback_still_ends_the_call(failing, monkeypatch):
    running, call, worker, _ = failing
    monkeypatch.setattr(apology, "load", lambda voice, kind: None)

    def broken(*_):
        raise RuntimeError("database down")

    call.run_tool = broken
    asyncio.run(running.fail_over("voice"))
    assert worker.cancelled == 1


def test_without_the_callers_number_it_asks_them_to_call_again(failing, monkeypatch):
    """A web call has no number: no empty callback, and no promise that someone will ring back."""
    running, call, worker, out = failing
    call.caller_phone = None
    kinds = []
    monkeypatch.setattr(apology, "load", lambda voice, kind: kinds.append(kind) or b"\x00\x01" * 10)
    asyncio.run(running.fail_over("brain (language model)"))
    assert kinds == ["retry"] and call.tools == [] and worker.cancelled == 1


def test_a_slow_team_alert_never_keeps_the_caller_waiting(failing, monkeypatch):
    running, call, worker, out = failing
    monkeypatch.setattr(apology, "load", lambda voice, kind: None)
    monkeypatch.setattr(health, "sarvam_failed", lambda *_, **__: time.sleep(1.5))

    async def go():
        began = time.monotonic()
        await running.fail_over("voice")
        took = time.monotonic() - began
        await asyncio.gather(*pl._alerts)  # let the alert finish before the loop closes
        return took

    assert asyncio.run(go()) < 1.0 and worker.cancelled == 1


class Part:
    is_usable = True


def error(processor, category=None, fatal=False):
    return ErrorFrame(error="x", fatal=fatal, processor=processor, category=category)


@pytest.mark.parametrize(
    "category", [ErrorCategory.QUOTA, ErrorCategory.AUTHENTICATION, ErrorCategory.AUTHORIZATION]
)
def test_out_of_credit_or_a_bad_key_gives_up_at_once(failing, category):
    running, *_ = failing
    assert running.gives_up(error(Part(), category))


def test_a_flaky_part_gives_up_on_its_second_error_in_20_seconds(failing, monkeypatch):
    running, *_ = failing
    brain, ear = Part(), Part()
    clock = [100.0]
    monkeypatch.setattr(pl.time, "monotonic", lambda: clock[0])
    assert not running.gives_up(error(brain, ErrorCategory.SERVER))
    assert not running.gives_up(error(ear, ErrorCategory.SERVER))  # another part: counted apart
    clock[0] += 25  # the first one is too old to count
    assert not running.gives_up(error(brain, ErrorCategory.CONNECTIVITY))
    clock[0] += 5
    assert running.gives_up(error(brain, ErrorCategory.SERVER))


def test_content_filtered_never_gives_up(failing):
    running, *_ = failing
    part = Part()
    for _ in range(3):
        assert not running.gives_up(error(part, ErrorCategory.CONTENT_FILTERED))


def test_repeated_rate_limits_give_up(failing, monkeypatch):
    """A 429 on every request (a plan limit) must not leave the caller waiting out the cap."""
    running, *_ = failing
    part = Part()
    clock = [50.0]
    monkeypatch.setattr(pl.time, "monotonic", lambda: clock[0])
    assert not running.gives_up(error(part, ErrorCategory.RATE_LIMIT))
    clock[0] += 3
    assert running.gives_up(error(part, ErrorCategory.RATE_LIMIT))


def test_one_refused_reconnect_doesnt_end_the_call(failing, monkeypatch):
    """Review on #97: Pipecat reports one refused reconnect of the ear as two errors ~10 ms apart.
    That is one failure; a second refusal seconds later still gives up."""
    running, *_ = failing
    ear = Part()
    clock = [100.0]
    monkeypatch.setattr(pl.time, "monotonic", lambda: clock[0])
    assert not running.gives_up(error(ear, ErrorCategory.CONNECTIVITY))  # "Unable to connect"
    clock[0] += 0.01
    assert not running.gives_up(error(ear, ErrorCategory.CONNECTIVITY))  # "attempt 1 failed"
    clock[0] += 4  # the next reconnect is refused too
    assert running.gives_up(error(ear, ErrorCategory.CONNECTIVITY))


def test_errors_with_no_part_never_add_up(failing):
    running, *_ = failing
    for _ in range(3):
        assert not running.gives_up(error(None, ErrorCategory.SERVER))
    assert running.gives_up(error(None, fatal=True))  # fatal still ends it


def test_a_callback_that_fails_is_logged_and_the_team_told(failing, monkeypatch):
    running, call, worker, out = failing
    monkeypatch.setattr(apology, "load", lambda voice, kind: None)
    told = []
    monkeypatch.setattr(health, "team_alert", lambda kind, text, *_: told.append((kind, text)) or 0)

    def broken(*_):
        raise RuntimeError("database down")

    call.run_tool = broken

    async def go():
        await running.fail_over("voice")
        await asyncio.gather(*pl._alerts)

    asyncio.run(go())
    assert worker.cancelled == 1
    lost = [text for kind, text in told if kind == "callback_not_saved"]
    assert len(lost) == 1 and "own-test" in lost[0]


def test_fatal_or_unusable_still_gives_up(failing):
    running, *_ = failing
    gone = Part()
    gone.is_usable = False
    assert running.gives_up(error(gone)) and running.gives_up(error(Part(), fatal=True))


@pytest.mark.parametrize(
    ("name", "part"),
    [
        ("SarvamRealtimeSTTService", "ear (speech to text)"),
        ("PatientLLM", "brain (language model)"),
        ("SarvamTTSService", "voice (text to speech)"),
        ("Other", "service"),
    ],
)
def test_the_alert_names_the_broken_part(name, part):
    processor = type(name, (), {})()
    if name == "PatientLLM":
        processor = type("SarvamLLMService", (), {})()
    assert pl._part(processor) == part
    assert pl._part(None) == "service"


def test_a_broken_part_no_longer_hangs_up_in_silence(conn):
    running = pl.build(VoiceCall("demo-clinic"), FrameProcessor(), Out(), "not-a-key")
    assert running.worker._processor_unusable_policy is ProcessorUnusablePolicy.CONTINUE
    assert isinstance(running.audio_out, Out)


def test_health_reports_sarvam_credit_and_the_recordings(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(health, "_last_failure", 0.0)
    monkeypatch.setattr(server, "_credit", "low")
    monkeypatch.setattr(server, "_credit_checked", True)
    monkeypatch.setattr(apology, "ready", lambda: False)
    body = TestClient(server.app).get("/healthz").json()
    assert body["sarvam"] == "ok" and body["credit"] == "low" and body["apology"] == "missing"


def test_credit_is_worked_out_once_after_a_restart(conn, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(server, "_credit", "unknown")
    monkeypatch.setattr(server, "_credit_checked", False)
    monkeypatch.setenv("SARVAM_PREPAID_RUPEES", "1000")
    monkeypatch.setenv("SARVAM_PREPAID_SINCE", "2000-01-01")
    assert TestClient(server.app).get("/healthz").json()["credit"] == "ok"
    assert server._credit_checked


def test_each_call_counts_its_spend(conn, monkeypatch):
    call = VoiceCall("demo-clinic", call_id="own-spend")
    call.started = True
    monkeypatch.setattr(server, "_credit", "unknown")  # put back after the test
    monkeypatch.setenv("SARVAM_PREPAID_RUPEES", "100")
    monkeypatch.setenv("SARVAM_PREPAID_SINCE", "2000-01-01")
    monkeypatch.setenv("SARVAM_LOW_CREDIT_RUPEES", "50")
    server._spend(call, 60.0)
    assert server._credit == "low"
    rows = conn.execute(
        "SELECT rupees FROM voice_spend WHERE tenant_id = ? AND call_id = ?",
        (conn.tid, "own-spend"),
    ).fetchall()
    assert [r["rupees"] for r in rows] == [60.0]


# --- Sarvam already down when the call starts ---------------------------------------------------


def test_the_apology_waits_for_the_call_to_connect(failing, monkeypatch):
    running, _, worker, out = failing
    running.connected.clear()
    monkeypatch.setattr(apology, "load", lambda voice, kind: b"\x00\x01" * 10)

    async def go():
        task = asyncio.create_task(running.fail_over("brain (language model)"))
        await asyncio.sleep(0.1)
        early = list(out.played)
        running.connected.set()
        await task
        return early

    assert asyncio.run(go()) == [] and len(out.played) == 1 and worker.cancelled == 1


def test_a_call_that_never_connects_still_ends(failing, monkeypatch):
    running, call, worker, out = failing
    running.connected.clear()
    told = []
    monkeypatch.setattr(pl, "CONNECT_WAIT_S", 0.05)
    monkeypatch.setattr(apology, "load", lambda voice, kind: b"\x00\x01" * 10)
    monkeypatch.setattr(health, "sarvam_failed", lambda *_, **said: told.append(said))

    async def go():
        await running.fail_over("brain (language model)")
        await asyncio.gather(*pl._alerts)

    asyncio.run(go())
    assert out.played == [] and worker.cancelled == 1 and len(call.tools) == 1
    assert told == [{"heard": False, "callback": True}]


class Down(FrameProcessor):
    """An ear whose account is empty: it fails the moment the call is built."""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, StartFrame):
            await self.push_error("402", category=ErrorCategory.QUOTA)
        await self.push_frame(frame, direction)


class Quiet(FrameProcessor):
    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


def test_a_caller_hears_the_apology_when_sarvam_is_down_from_the_start(conn, monkeypatch):
    """A real WebRTC call inside this process: the recording must arrive as sound, not just be
    queued. Before the fix all of it was lost and the caller heard silence."""
    from aiortc import AudioStreamTrack, RTCPeerConnection, RTCSessionDescription

    monkeypatch.setattr(health, "_last_failure", 0.0)
    health._last_alert.clear()
    # No STUN, so no network.
    monkeypatch.setattr(server, "_webrtc", server.SmallWebRTCRequestHandler())
    monkeypatch.setattr(pl, "_hear", lambda *_: Down())
    monkeypatch.setattr(pl, "_speak", lambda *_: Quiet())
    half = pl.RATE_OUT // 880  # a 440 Hz tone for one second: the codec drops a flat signal
    loud = (b"\x00\x20" * half + b"\x00\xe0" * half) * 440
    monkeypatch.setattr(apology, "load", lambda voice, kind: loud)

    async def go():
        pc, heard = RTCPeerConnection(), []

        @pc.on("track")
        def on_track(track):
            async def listen():
                while True:
                    heard.append(int(abs((await track.recv()).to_ndarray()).max()))

            pc.listening = asyncio.create_task(listen())

        pc.addTrack(AudioStreamTrack())
        pc.createDataChannel("events")
        await pc.setLocalDescription(await pc.createOffer())
        body = server.Offer(business="demo-clinic", sdp=pc.localDescription.sdp, type="offer")
        who = server.Who(public_id="demo-clinic", max_seconds=30)
        answer = await server._connect(body, who, "not-a-key")
        assert server._calls, "the call is running"
        await asyncio.sleep(0.5)  # a slower network: the failure comes well before the connection
        await pc.setRemoteDescription(RTCSessionDescription(**answer))
        await asyncio.wait_for(asyncio.gather(*server._calls), 15)
        await pc.close()
        pc.listening.cancel()
        return sum(level > 1000 for level in heard) * 0.02

    assert asyncio.run(go()) > 0.7, "most of the one-second recording was heard"


def test_the_service_asks_for_its_public_address(monkeypatch):
    monkeypatch.delenv("VOICE_STUN_URL", raising=False)
    monkeypatch.delenv("VOICE_LOCAL", raising=False)
    assert [s.urls for s in server.ice_servers()] == [server.STUN_URL]
    assert server._webrtc._ice_servers is not None, "calls are given this list"
    monkeypatch.setenv("VOICE_LOCAL", "1")
    assert server.ice_servers() == [], "a local test doesn't wait for it"
    monkeypatch.setenv("VOICE_STUN_URL", "stun:example.com:3478")
    assert [s.urls for s in server.ice_servers()] == ["stun:example.com:3478"]
    monkeypatch.setenv("VOICE_STUN_URL", "off")
    assert server.ice_servers() == []
    monkeypatch.setenv("VOICE_STUN_URL", "https://example.com")
    with pytest.raises(ValueError, match="VOICE_STUN_URL"):
        server.ice_servers()
