"""ADR-0044 / pilot-ready plan D-6: the scheduled tick the Cloudflare Worker's cron calls."""

import pytest
from conftest import FIXED_NOW
from fastapi.testclient import TestClient

from src.core import config, db
from src.main import app
from src.workers import tick

SECRET = "t" * 40


def at(hour, minute=0, day=0):
    """A moment in IST on the test's fixed day (FIXED_NOW is 09:00 IST)."""
    from datetime import timedelta

    return FIXED_NOW.replace(hour=hour, minute=minute) + timedelta(days=day)


@pytest.fixture
def client(isolated, monkeypatch):
    for name in ("TICK_SECRET", "TICK_DAY_S", "TICK_NIGHT_S"):
        monkeypatch.delenv(name, raising=False)
    with TestClient(app) as c:
        yield c


def secret(isolated, value=SECRET, extra=""):
    isolated.write_text(f"TICK_SECRET={value}\n{extra}", encoding="utf-8")


def post(client, key=SECRET):
    return client.post("/api/internal/tick", headers={"X-Tick-Secret": key})


def tick_at(client, monkeypatch, moment):
    monkeypatch.setattr(config, "now", lambda: moment)
    return post(client).json()


def last():
    conn = db.connect_unchecked()
    try:
        return tick.last_tick(conn)
    finally:
        conn.close()


def missed_logs(caplog):
    return [r.getMessage() for r in caplog.records if "since the last tick" in r.getMessage()]


# --- the endpoint ------------------------------------------------------------------------------


def test_without_a_secret_the_tick_is_off(client, isolated):
    r = post(client)
    assert r.status_code == 503 and r.json()["code"] == "TICK_NOT_CONFIGURED"
    secret(isolated, "too-short")
    assert post(client).status_code == 503


@pytest.mark.parametrize("key", ["", "wrong", SECRET + "x", SECRET[:-1]])
def test_only_the_shared_secret_runs_it(client, isolated, key):
    secret(isolated)
    r = post(client, key)
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHENTICATED"
    assert last() is None, "a refused tick changes nothing"


def test_a_tick_is_recorded_and_needs_no_session_or_csrf_header(client, isolated):
    secret(isolated)
    r = post(client)
    assert r.status_code == 200 and r.json() == {"ok": True, "late_by_s": 0, "jobs": {}}
    assert last() == FIXED_NOW.replace(microsecond=0)


# --- how often, and missed ticks (review on #104) ----------------------------------------------


def test_day_and_night_intervals():
    assert tick.interval_s(at(8, 30)) == 900 and tick.interval_s(at(21, 15)) == 900
    assert tick.interval_s(at(8, 29)) == 3600 and tick.interval_s(at(21, 16)) == 3600
    assert tick.interval_s(at(2)) == 3600


def test_one_missed_day_tick_is_logged(client, isolated, monkeypatch, caplog):
    secret(isolated)
    assert tick_at(client, monkeypatch, at(9))["late_by_s"] == 0
    assert tick_at(client, monkeypatch, at(9, 20))["late_by_s"] == 0  # within 1.5 intervals
    r = tick_at(client, monkeypatch, at(9, 50))  # the 9:35 tick never came
    assert r["late_by_s"] == 30 * 60 - 900
    assert missed_logs(caplog) == ["tick: 30 min since the last tick, about 1 missed"]


def test_a_missed_night_tick_is_logged(client, isolated, monkeypatch, caplog):
    secret(isolated)
    tick_at(client, monkeypatch, at(23))
    assert tick_at(client, monkeypatch, at(0, day=1))["late_by_s"] == 0
    assert tick_at(client, monkeypatch, at(2, day=1))["late_by_s"] == 3600
    assert missed_logs(caplog) == ["tick: 120 min since the last tick, about 1 missed"]


def test_the_day_night_switch_is_not_a_miss(client, isolated, monkeypatch, caplog):
    secret(isolated)
    tick_at(client, monkeypatch, at(21, 15))  # the day's last tick
    assert tick_at(client, monkeypatch, at(22))["late_by_s"] == 0  # the night's first
    for hour in (23, 0, 1, 2, 3, 4, 5, 6, 7, 8):  # the night's hourly ticks, the last at 8:00
        tick_at(client, monkeypatch, at(hour, day=0 if hour == 23 else 1))
    assert tick_at(client, monkeypatch, at(8, 30, day=1))["late_by_s"] == 0  # the day's first
    assert missed_logs(caplog) == []


def test_the_intervals_can_be_changed(client, isolated, monkeypatch):
    secret(isolated, extra="TICK_DAY_S=60\n")
    tick_at(client, monkeypatch, at(9))
    assert tick_at(client, monkeypatch, at(9, 3))["late_by_s"] == 120


# --- jobs --------------------------------------------------------------------------------------


def test_every_job_runs_and_one_failing_job_doesnt_stop_the_others(client, isolated, monkeypatch):
    secret(isolated)
    seen = []

    def broken(conn):
        raise RuntimeError("no WhatsApp today")

    monkeypatch.setattr(
        tick,
        "JOBS",
        [("first", lambda conn: seen.append("first")), ("broken", broken), ("last", seen.append)],
    )
    r = post(client)
    assert r.json()["jobs"] == {"first": "ok", "broken": "failed", "last": "ok"}
    assert seen[0] == "first" and len(seen) == 2


def write(conn, key):
    conn.execute(
        "INSERT INTO ops_state (key, value, updated_at) VALUES (?, ?, ?)", (key, "v", db.stamp())
    )


def saved(key):
    conn = db.connect_unchecked()
    try:
        return conn.execute("SELECT 1 FROM ops_state WHERE key = ?", (key,)).fetchone() is not None
    finally:
        conn.close()


def test_a_failed_jobs_half_done_writes_are_not_saved_by_the_next_job(
    client, isolated, monkeypatch
):
    secret(isolated)

    def half_done(conn):
        write(conn, "half-done")
        raise RuntimeError("stopped halfway")

    monkeypatch.setattr(
        tick, "JOBS", [("half", half_done), ("good", lambda conn: write(conn, "good"))]
    )
    assert post(client).json()["jobs"] == {"half": "failed", "good": "ok"}
    assert not saved("half-done") and saved("good")


def test_a_sql_error_in_one_job_doesnt_break_the_next(client, isolated, monkeypatch):
    """On Postgres a failed statement aborts the transaction until a rollback."""
    secret(isolated)

    def bad_sql(conn):
        conn.execute("SELECT * FROM ops_state WHERE no_such_column = 1")

    monkeypatch.setattr(
        tick, "JOBS", [("bad", bad_sql), ("good", lambda conn: write(conn, "after"))]
    )
    assert post(client).json()["jobs"] == {"bad": "failed", "good": "ok"}
    assert saved("after")
