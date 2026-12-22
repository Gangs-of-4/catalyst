"""Running on a serverless host (Vercel, issue #71): no .env writes, no startup sync thread, and an
admin-only way to re-sync every assistant after a deploy."""

import pytest
from conftest import APP_HEADERS
from fastapi.testclient import TestClient

from src.api import sync
from src.core import config
from src.main import app

ADMIN_PASSWORD = "admin-pass-1234567"


def test_set_env_refuses_on_vercel(monkeypatch, tmp_path):
    monkeypatch.setenv("VERCEL", "1")
    target = tmp_path / "serverless.env"
    monkeypatch.setenv("CATALYST_ENV_FILE", str(target))
    with pytest.raises(RuntimeError, match="environment variables"):
        config.set_env({"SESSION_SECRET": "x"})
    assert not target.exists()


def test_set_env_writes_locally(monkeypatch, tmp_path):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("CATALYST_ENV_FILE", str(tmp_path / ".env"))
    config.set_env({"SOME_KEY": "v"})
    assert "SOME_KEY=v" in (tmp_path / ".env").read_text(encoding="utf-8")


def test_templates_are_found():
    assert (config.VERTICALS_DIR / "clinic" / "agent-prompt.md").exists()


def test_no_startup_sync_thread_on_vercel(isolated, monkeypatch):
    started = []
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setattr("src.main.env", lambda k, d="": "x" if k == "DATABASE_URL" else "")
    monkeypatch.setattr(sync, "sync_demo_agents", lambda: started.append(1))
    with TestClient(app, headers=APP_HEADERS) as c:
        assert c.get("/healthz").status_code == 200
    assert started == []


@pytest.fixture
def admin_env(isolated, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PASSWORD)
    from src.accounts import service

    service._admin_failures.clear()
    service._admin_all_failures.clear()


def test_sync_agents_needs_admin(admin_env):
    with TestClient(app, headers=APP_HEADERS) as c:
        assert c.post("/api/admin/sync-agents").status_code == 401


def test_sync_agents_resyncs_every_business(admin_env, monkeypatch):
    seen = []
    monkeypatch.setattr(sync, "sync_agent", lambda tid: seen.append(tid) or "Agent updated.")
    with TestClient(app, headers=APP_HEADERS) as c:
        assert c.post("/api/admin/login", json={"password": ADMIN_PASSWORD}).status_code == 200
        r = c.post("/api/admin/sync-agents")
    assert r.status_code == 200
    assert set(r.json()["agents"]) == set(seen) and seen  # the demo businesses at least
    assert r.json()["not_done"] == []


def test_sync_agents_only_some(admin_env, monkeypatch):
    seen = []
    monkeypatch.setattr(sync, "sync_agent", lambda tid: seen.append(tid) or "Agent updated.")
    with TestClient(app, headers=APP_HEADERS) as c:
        assert c.post("/api/admin/login", json={"password": ADMIN_PASSWORD}).status_code == 200
        everyone = list(c.post("/api/admin/sync-agents").json()["agents"])
        seen.clear()
        r = c.post("/api/admin/sync-agents", json={"only": everyone[:1]})
    assert list(r.json()["agents"]) == everyone[:1] == seen


def test_sync_all_stops_waiting_at_the_budget(isolated, monkeypatch):
    import time

    monkeypatch.setattr(sync, "SYNC_ALL_BUDGET_S", 0.2)
    monkeypatch.setattr(sync, "sync_agent", lambda tid: time.sleep(1) or "late")
    from src import seed
    from src.core import db

    conn = db.connect()
    seed.ensure(conn)
    conn.close()
    out = sync.sync_all_agents()
    assert out["agents"] == {} and out["not_done"]


def test_sync_all_never_raises_on_db_error(monkeypatch):
    from src.core import db

    def boom():
        raise OSError("down")

    monkeypatch.setattr(db, "connect_unchecked", boom)
    out = sync.sync_all_agents()
    assert out["agents"] == {} and "error" in out


def test_vercel_without_database_url_fails_clearly(isolated, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"), TestClient(app):
        pass
