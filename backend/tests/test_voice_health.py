"""Issue #86 (V7, never silent): the team's alerts, the voice service's health, the credit count and
the recorded apology. No Pipecat needed, so these run in the main test job."""

import base64
import io
import wave

import httpx
import pytest

from src.core import db, tenancy
from src.providers.voice_orchestrator.pipecat import apology, health

NUMBERS = "98765 43210, not-a-number, +91 91234 56780"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for name in (
        "TEAM_ALERT_WHATSAPP",
        "SARVAM_PREPAID_RUPEES",
        "SARVAM_PREPAID_SINCE",
        "SARVAM_LOW_CREDIT_RUPEES",
        "SARVAM_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    health._last_alert.clear()
    monkeypatch.setattr(health, "_last_failure", 0.0)


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(
        health.twilio_whatsapp, "send", lambda to, body: out.append((to, body)) or True
    )
    return out


def demo_conn():
    conn = db.connect_unchecked()
    tid = tenancy.by_public_id(conn, "demo-clinic")["id"]
    return conn, db.connect().for_tenant(tid)


# --- alerts ------------------------------------------------------------------------------------


def test_team_numbers_skip_bad_ones(monkeypatch):
    monkeypatch.setenv("TEAM_ALERT_WHATSAPP", NUMBERS)
    assert health.team_numbers() == ["+919876543210", "+919123456780"]


def test_an_alert_goes_to_every_team_number_once_an_hour(monkeypatch, sent):
    monkeypatch.setenv("TEAM_ALERT_WHATSAPP", NUMBERS)
    assert health.team_alert("sarvam_down", "down", now=1000) == 2
    assert health.team_alert("sarvam_down", "down again", now=1000 + 60) == 0
    assert health.team_alert("sarvam_low_credit", "low", now=1000 + 60) == 2  # another kind
    assert health.team_alert("sarvam_down", "down", now=1000 + health.ALERT_EVERY_S) == 2
    assert [to for to, _ in sent].count("+919876543210") == 3


def test_no_numbers_means_log_only(sent):
    assert health.team_alert("sarvam_down", "down", now=1000) == 0
    assert sent == []


def test_a_failed_send_never_breaks_anything(monkeypatch):
    monkeypatch.setenv("TEAM_ALERT_WHATSAPP", NUMBERS)

    def boom(to, body):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(health.twilio_whatsapp, "send", boom)
    assert health.team_alert("sarvam_down", "down", now=1000) == 0


def test_a_sarvam_failure_is_failing_for_ten_minutes_and_alerts(monkeypatch, sent):
    monkeypatch.setenv("TEAM_ALERT_WHATSAPP", "98765 43210")
    assert health.status(now=5000) == "ok"
    health.sarvam_failed("voice (text to speech)", "own-abc", now=5000, heard=True, callback=True)
    assert health.status(now=5000 + 60) == "failing"
    assert health.status(now=5000 + health.FAILING_FOR_S) == "ok"
    _, body = sent[0]
    assert "voice (text to speech)" in body and "own-abc" in body
    assert "heard the apology, and an urgent callback was logged" in body


def test_the_alert_never_claims_a_callback_or_apology_that_wasnt(monkeypatch, sent):
    monkeypatch.setenv("TEAM_ALERT_WHATSAPP", "98765 43210")
    health.sarvam_failed("voice (text to speech)", "own-abc", now=5000, heard=False, callback=False)
    assert "did NOT hear the apology, and no callback was logged" in sent[0][1]


# --- credit ------------------------------------------------------------------------------------


def test_spend_is_one_row_per_call(conn):
    conn, scoped = demo_conn()
    try:
        health.record_spend(scoped, "own-1", 1.25)
        health.record_spend(scoped, "own-1", 2.5)  # saved again on a retry: replaced, not added
        health.record_spend(scoped, "own-2", 1.0)
        rows = conn.execute("SELECT call_id, rupees FROM voice_spend ORDER BY call_id").fetchall()
        assert [(r["call_id"], r["rupees"]) for r in rows] == [("own-1", 2.5), ("own-2", 1.0)]
    finally:
        conn.close()


def test_credit_is_unknown_until_the_team_sets_the_top_up(conn, monkeypatch, sent):
    conn, _ = demo_conn()
    try:
        assert health.credit_left(conn) is None
        monkeypatch.setenv("SARVAM_PREPAID_RUPEES", "1000")
        assert health.credit_left(conn) is None  # no date yet
        monkeypatch.setenv("SARVAM_PREPAID_SINCE", "not a date")
        assert health.check_credit(conn) == "unknown"
        assert sent == []
    finally:
        conn.close()


def test_low_credit_counts_spend_since_the_top_up_and_alerts(conn, monkeypatch, sent):
    monkeypatch.setenv("TEAM_ALERT_WHATSAPP", "98765 43210")
    monkeypatch.setenv("SARVAM_PREPAID_RUPEES", "1000")
    monkeypatch.setenv("SARVAM_PREPAID_SINCE", "2000-01-01")
    conn, scoped = demo_conn()
    try:
        health.record_spend(scoped, "own-1", 700)
        assert health.credit_left(conn) == pytest.approx(300)
        assert health.check_credit(conn, now=1000) == "ok"
        health.record_spend(scoped, "own-2", 150)
        assert health.check_credit(conn, now=1000) == "low"
        assert health.check_credit(conn, now=1060) == "low"
        assert len(sent) == 1 and "150" in sent[0][1]  # Rs 150 left, said once an hour
        monkeypatch.setenv("SARVAM_PREPAID_SINCE", "2999-01-01")  # topped up later: old spend
        assert health.credit_left(conn) == pytest.approx(1000)
    finally:
        conn.close()


# --- the recording -----------------------------------------------------------------------------


def wav(rate=apology.RATE, channels=1, frames=2400) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * frames * channels)
    return buf.getvalue()


def test_the_recording_loads_only_in_the_calls_format(tmp_path, monkeypatch):
    monkeypatch.setattr(apology, "HERE", tmp_path)
    assert apology.load("female") is None  # not made yet
    apology.path("female").write_bytes(wav())
    pcm = apology.load("female")
    assert pcm is not None and apology.seconds(pcm) == pytest.approx(0.1)
    assert apology.load("female", "retry") is None  # its own file
    apology.path("female", "retry").write_bytes(wav(frames=4800))
    assert apology.seconds(apology.load("female", "retry")) == pytest.approx(0.2)
    apology.path("male").write_bytes(wav(rate=16000))
    assert apology.load("male") is None
    apology.path("female").write_bytes(b"not a wav")
    assert apology.load("female") is None
    assert apology.path("robot").name == "apology_callback_female.wav"
    assert apology.path("male", "nonsense").name == "apology_callback_male.wav"


def test_ready_needs_all_four_recordings(tmp_path, monkeypatch):
    monkeypatch.setattr(apology, "HERE", tmp_path)
    assert not apology.ready()
    for voice in apology.VOICES:
        for kind in apology.LINES:
            apology.path(voice, kind).write_bytes(wav())
    assert apology.ready()
    apology.path("male", "retry").unlink()
    assert not apology.ready()


def test_the_lines_name_no_business_type_and_only_one_promises_a_call():
    for line in apology.LINES.values():
        assert "clinic" not in line.lower() and "doctor" not in line.lower()
    assert "call करेगी" in apology.LINES["callback"] and "call करेगी" not in apology.LINES["retry"]


def test_generate_checks_what_sarvam_sends(monkeypatch):
    def reply(status, audio=b""):
        body = {"audios": [base64.b64encode(audio).decode()]}
        return lambda *a, **k: httpx.Response(status, json=body, request=httpx.Request("POST", "x"))

    monkeypatch.setattr(apology.httpx, "post", reply(200, wav()))
    assert apology.generate("female", "key") == wav()
    monkeypatch.setattr(apology.httpx, "post", reply(200, wav(rate=22050)))
    with pytest.raises(RuntimeError, match="mono 16-bit 24000"):
        apology.generate("female", "key")
    monkeypatch.setattr(apology.httpx, "post", reply(403))
    with pytest.raises(RuntimeError, match="HTTP 403"):
        apology.generate("male", "key")


def test_the_script_needs_a_key(capsys):
    assert apology.main() == 1
    assert "SARVAM_API_KEY" in capsys.readouterr().out
