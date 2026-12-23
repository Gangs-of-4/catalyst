"""The voice service takes the business and the time limit from the signed call token (issue #85,
contracts.md §6.3), never from the browser, and starts one call per token. Skipped where
requirements-voice.txt isn't installed; CI runs it in the "Voice service" job. No Sarvam call."""

import asyncio
import time

import pytest

pytest.importorskip("pipecat")

from fastapi.testclient import TestClient  # noqa: E402

from src.core import call_token, db, tenancy  # noqa: E402
from src.providers.voice_orchestrator.pipecat import server  # noqa: E402

SECRET = "s" * 40


def demo_tid():
    conn = db.connect_unchecked()
    try:
        return tenancy.by_public_id(conn, "demo-clinic")["id"]
    finally:
        conn.close()


@pytest.fixture
def svc(conn, monkeypatch):
    """The service with a token secret and a key, and `_connect` stubbed to record who it got."""
    for name in ("VOICE_LOCAL", "VOICE_MAX_CALLS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VOICE_TOKEN_SECRET", SECRET)
    monkeypatch.setenv("SARVAM_API_KEY", "not-a-key")
    server._used.clear()
    seen = []

    async def fake_connect(body, who, key):
        seen.append(who)
        return {"sdp": "v=0", "type": "answer"}

    monkeypatch.setattr(server, "_connect", fake_connect)
    client = TestClient(server.app)
    client.seen = seen
    return client


def offer(token=None, **extra):
    body = {"sdp": "v=0", "type": "offer", **extra}
    if token is not None:
        body["token"] = token
    return body


def test_the_business_and_limit_come_from_the_token(svc):
    token, call_id = call_token.issue(demo_tid(), "demo-clinic", 95)
    r = svc.post("/offer", json=offer(token))
    assert r.status_code == 200, r.text
    who = svc.seen[0]
    assert (who.public_id, who.tenant_id, who.call_id, who.max_seconds) == (
        "demo-clinic",
        demo_tid(),
        call_id,
        95,
    )


def test_a_token_starts_one_call_only(svc):
    token, _ = call_token.issue(demo_tid(), "demo-clinic", 95)
    assert svc.post("/offer", json=offer(token)).status_code == 200
    r = svc.post("/offer", json=offer(token))
    assert r.status_code == 403 and "already started" in r.json()["detail"]


def test_a_call_that_didnt_start_gives_its_token_back(svc, monkeypatch):
    monkeypatch.setenv("VOICE_MAX_CALLS", "0")  # all lines busy
    token, _ = call_token.issue(demo_tid(), "demo-clinic", 95)
    assert svc.post("/offer", json=offer(token)).status_code == 503
    monkeypatch.delenv("VOICE_MAX_CALLS")
    assert svc.post("/offer", json=offer(token)).status_code == 200


def test_a_call_that_started_keeps_its_token_used_even_if_the_answer_fails(conn, monkeypatch):
    """Review on #96: an error after the call task exists must not free the token for a second call."""
    monkeypatch.setenv("VOICE_TOKEN_SECRET", SECRET)
    monkeypatch.setenv("SARVAM_API_KEY", "not-a-key")
    monkeypatch.delenv("VOICE_MAX_CALLS", raising=False)
    server._used.clear()
    runs = []

    async def fake_run(call, connection, key, max_seconds):
        runs.append(call.call_id)

    async def start_then_fail(_request, start):
        await start(object())
        raise RuntimeError("the answer couldn't be made")

    monkeypatch.setattr(server, "_run", fake_run)
    monkeypatch.setattr(server._webrtc, "handle_web_request", start_then_fail)
    token, call_id = call_token.issue(demo_tid(), "demo-clinic", 95)

    async def go():
        first = await asyncio.gather(
            server.offer(server.Offer(**offer(token))), return_exceptions=True
        )
        second = await asyncio.gather(
            server.offer(server.Offer(**offer(token))), return_exceptions=True
        )
        await asyncio.sleep(0)  # let the started task run
        return first[0], second[0]

    first, second = asyncio.run(go())
    assert isinstance(first, RuntimeError)
    assert isinstance(second, server.HTTPException) and second.status_code == 403
    assert runs == [call_id], "one token, one call"
    assert call_id in server._used


@pytest.mark.parametrize("token", ["", "abc", "abc.def"])
def test_a_bad_token_is_refused(svc, token):
    r = svc.post("/offer", json=offer(token))
    assert r.status_code in (403, 422)
    assert not svc.seen


def test_an_expired_token_is_refused(svc):
    token, _ = call_token.issue(demo_tid(), "demo-clinic", 95, now=time.time() - 120)
    r = svc.post("/offer", json=offer(token))
    assert r.status_code == 403 and not svc.seen


def test_a_token_from_another_secret_is_refused(svc, monkeypatch):
    token, _ = call_token.issue(demo_tid(), "demo-clinic", 95)
    monkeypatch.setenv("VOICE_TOKEN_SECRET", "o" * 40)
    assert svc.post("/offer", json=offer(token)).status_code == 403


def test_no_token_and_no_local_mode_is_refused(svc):
    r = svc.post("/offer", json=offer(business="demo-clinic"))
    assert r.status_code == 403 and "call token" in r.json()["detail"]


def test_token_and_business_together_are_refused(svc):
    token, _ = call_token.issue(demo_tid(), "demo-clinic", 95)
    assert svc.post("/offer", json=offer(token, business="demo-clinic")).status_code == 422
    assert svc.post("/offer", json=offer()).status_code == 422  # neither


def test_no_secret_means_no_token_calls(svc, monkeypatch):
    token, _ = call_token.issue(demo_tid(), "demo-clinic", 95)
    monkeypatch.delenv("VOICE_TOKEN_SECRET")
    assert svc.post("/offer", json=offer(token)).status_code == 503


def test_token_calls_are_not_limited_to_sqlite(svc, monkeypatch):
    """Only the local mode, where the browser names the business, is kept off the live database."""
    token, _ = call_token.issue(demo_tid(), "demo-clinic", 95)
    monkeypatch.setattr(server.db, "dialect", lambda: "postgres")
    assert svc.post("/offer", json=offer(token)).status_code == 200


def test_a_token_naming_another_business_is_refused(conn, monkeypatch):
    """The token's public_id and tid must be the same business: a token can't be pointed elsewhere."""
    monkeypatch.setenv("VOICE_TOKEN_SECRET", SECRET)
    monkeypatch.setenv("SARVAM_API_KEY", "not-a-key")
    server._used.clear()
    token, _ = call_token.issue("some-other-tenant", "demo-clinic", 95)

    async def go():
        return await server.offer(server.Offer(**offer(token)))

    with pytest.raises(server.HTTPException) as e:
        asyncio.run(go())
    assert e.value.status_code == 403
    assert not server._used, "a refused call gives its token back"


def test_only_listed_origins_may_call(monkeypatch):
    """A fresh app with the same CORS setup: no module reload, so other tests aren't affected."""
    from fastapi import FastAPI

    monkeypatch.setenv("VOICE_ALLOWED_ORIGINS", " https://app.example.test/ , ")
    assert server.allowed_origins() == ["https://app.example.test"]
    app = FastAPI()
    app.post("/offer")(lambda: {})
    server.add_cors(app, server.allowed_origins())

    def preflight(origin):
        return TestClient(app).options(
            "/offer", headers={"Origin": origin, "Access-Control-Request-Method": "POST"}
        )

    assert preflight("https://app.example.test").headers.get("access-control-allow-origin") == (
        "https://app.example.test"
    )
    assert "access-control-allow-origin" not in preflight("https://evil.example.test").headers
    monkeypatch.delenv("VOICE_ALLOWED_ORIGINS")
    assert server.allowed_origins() == []


def test_a_token_can_never_outlast_the_services_own_cap(svc, monkeypatch):
    monkeypatch.setenv("VOICE_MAX_CALL_SECONDS", "120")
    token, _ = call_token.issue(demo_tid(), "demo-clinic", 9999)
    assert svc.post("/offer", json=offer(token)).status_code == 200
    assert svc.seen[0].max_seconds == 120
