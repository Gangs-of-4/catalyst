"""ADR-0044 / pilot-ready plan D-6: the scheduled tick the Cloudflare Worker's cron calls."""

import pytest
from conftest import FIXED_NOW
from fastapi.testclient import TestClient

from src.core import config, db
from src.main import app
from src.workers import tick

SECRET = "t" * 40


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


# --- the schedule and missed ticks (reviews on #104) ------------------------------------------


def at(hour, minute=0, second=0, day=0):
    """A moment in IST on the test's fixed day (FIXED_NOW is 09:00 IST)."""
    from datetime import timedelta

    return FIXED_NOW.replace(hour=hour, minute=minute, second=second) + timedelta(days=day)


def test_the_slots_match_the_workers_two_crons():
    assert tick.is_slot(at(8, 30)) and tick.is_slot(at(8, 45)) and tick.is_slot(at(21, 15))
    assert not tick.is_slot(at(8, 40)) and not tick.is_slot(at(21, 30))
    assert tick.is_slot(at(22)) and tick.is_slot(at(8)) and not tick.is_slot(at(22, 15))
    assert tick.next_slot(at(21, 15)) == at(22) and tick.next_slot(at(8)) == at(8, 30)
    assert tick.next_slot(at(19, 45, 20)) == at(20)


@pytest.mark.parametrize(
    ("last", "now", "missed"),
    [
        (at(8), at(9, 30), 4),  # the clinic's first hour: 08:30, 08:45, 09:00, 09:15
        (at(7), at(8, 30), 1),  # 08:00, the night's last
        (at(21), at(22), 1),  # 21:15, the day's last
        (at(19, 45, 20), at(21, 15, 20), 5),  # 20:00 to 21:00, each tick 20 s late
        (at(9), at(9, 50), 2),  # in the day
        (at(23), at(2, day=1), 2),  # at night: 00:00, 01:00
    ],
)
def test_missed_ticks_are_logged_at_any_hour(
    client, isolated, monkeypatch, caplog, last, now, missed
):
    secret(isolated)
    tick_at(client, monkeypatch, last)
    r = tick_at(client, monkeypatch, now)
    assert r["late_by_s"] == int((now - tick.next_slot(last)).total_seconds())
    (log,) = missed_logs(caplog)
    assert log.endswith(f"about {missed} missed")


def test_a_full_day_of_ticks_on_time_or_20_seconds_late_never_alarms(
    client, isolated, monkeypatch, caplog
):
    from datetime import timedelta

    secret(isolated)
    for delay in (0, 20):
        t = tick.next_slot(at(9)) + timedelta(seconds=delay)
        for _ in range(70):  # day and night slots, past both switches
            tick_at(client, monkeypatch, t)
            t = tick.next_slot(t) + timedelta(seconds=delay)
    assert missed_logs(caplog) == []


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
