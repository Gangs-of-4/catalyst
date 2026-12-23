"""ADR-0044 / pilot-ready plan D-6: the scheduled tick the Cloudflare Worker's cron calls."""

from datetime import timedelta

import pytest
from conftest import FIXED_NOW
from fastapi.testclient import TestClient

from src.core import config, db
from src.main import app
from src.workers import tick

SECRET = "t" * 40


@pytest.fixture
def client(isolated, monkeypatch):
    monkeypatch.delenv("TICK_SECRET", raising=False)
    monkeypatch.delenv("TICK_EVERY_S", raising=False)
    with TestClient(app) as c:
        yield c


def secret(isolated, value=SECRET):
    isolated.write_text(f"TICK_SECRET={value}\n", encoding="utf-8")


def post(client, key=SECRET):
    return client.post("/api/internal/tick", headers={"X-Tick-Secret": key})


def last(raw_conn=None):
    conn = db.connect_unchecked()
    try:
        return tick.last_tick(conn)
    finally:
        conn.close()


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


def test_a_missed_tick_is_logged(client, isolated, monkeypatch, caplog):
    secret(isolated)
    assert post(client).json()["late_by_s"] == 0
    monkeypatch.setattr(config, "now", lambda: FIXED_NOW + timedelta(minutes=8))
    assert post(client).json()["late_by_s"] == 0  # within twice the interval: on time
    monkeypatch.setattr(config, "now", lambda: FIXED_NOW + timedelta(minutes=40))
    assert post(client).json()["late_by_s"] == 32 * 60 - 300
    missed = [r.getMessage() for r in caplog.records if "since the last tick" in r.getMessage()]
    assert missed == ["tick: 32 min since the last tick, about 5 missed"]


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


def test_the_interval_can_be_changed(client, isolated, monkeypatch):
    isolated.write_text(f"TICK_SECRET={SECRET}\nTICK_EVERY_S=60\n", encoding="utf-8")
    post(client)
    monkeypatch.setattr(config, "now", lambda: FIXED_NOW + timedelta(minutes=3))
    assert post(client).json()["late_by_s"] == 120
