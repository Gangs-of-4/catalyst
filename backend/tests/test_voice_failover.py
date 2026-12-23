"""Issue #86 (V7): when Sarvam stops working mid-call, the caller hears the recorded apology, a person
is asked to call back, the team is told, and the call ends. Skipped where requirements-voice.txt
isn't installed; CI runs it in the "Voice service" job. No Sarvam call is made."""

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("pipecat")

from pipecat.frames.frames import OutputAudioRawFrame  # noqa: E402
from pipecat.pipeline.worker import ProcessorUnusablePolicy  # noqa: E402
from pipecat.processors.frame_processor import FrameProcessor  # noqa: E402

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

    def __init__(self):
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
    return running, call, worker, out


def test_the_caller_hears_the_apology_and_a_person_calls_back(failing, monkeypatch):
    running, call, worker, out = failing
    monkeypatch.setattr(apology, "load", lambda voice: b"\x00\x01" * 2400)
    asyncio.run(running.fail_over("voice (text to speech)"))
    (frame,) = out.played
    assert isinstance(frame, OutputAudioRawFrame) and frame.sample_rate == pl.RATE_OUT
    ((tool_call_id, name, args),) = call.tools
    assert name == "create_callback" and args["urgent"] and args["reason"] == "failover"
    assert tool_call_id == "own-test:service-down"  # retried, it changes nothing
    assert running.ended_reason == "voice-service-error"
    assert worker.cancelled == 1
    assert health.status() == "failing"


def test_without_a_recording_the_callback_still_happens(failing, monkeypatch):
    running, call, worker, out = failing
    monkeypatch.setattr(apology, "load", lambda voice: None)
    asyncio.run(running.fail_over("ear (speech to text)"))
    assert out.played == [] and len(call.tools) == 1 and worker.cancelled == 1


def test_it_fails_over_once(failing, monkeypatch):
    running, call, worker, _ = failing
    monkeypatch.setattr(apology, "load", lambda voice: None)

    async def twice():
        await asyncio.gather(running.fail_over("voice"), running.fail_over("ear"))

    asyncio.run(twice())
    assert len(call.tools) == 1 and worker.cancelled == 1


def test_a_failed_callback_still_ends_the_call(failing, monkeypatch):
    running, call, worker, _ = failing
    monkeypatch.setattr(apology, "load", lambda voice: None)

    def broken(*_):
        raise RuntimeError("database down")

    call.run_tool = broken
    asyncio.run(running.fail_over("voice"))
    assert worker.cancelled == 1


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


def test_health_reports_sarvam_and_credit(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(health, "_last_failure", 0.0)
    monkeypatch.setattr(server, "_credit", "low")
    body = TestClient(server.app).get("/healthz").json()
    assert body["sarvam"] == "ok" and body["credit"] == "low"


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
