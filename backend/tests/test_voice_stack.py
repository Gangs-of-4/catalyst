"""Issue #85 (V6, backend part): the `voice_stack` setting, the signed call token, and the admin
switch between Vapi and our own voice stack (ADR-0040, contracts.md §6.3)."""

import httpx
import pytest
from conftest import APP_HEADERS
from fastapi.testclient import TestClient
from test_setup import current

from src.api import try_page
from src.core import call_token, db, tenancy
from src.core import settings as cs
from src.main import app

DEMO = "demo-clinic"
SECRET = "s" * 40
URL = "https://voice.example.test"
ADMIN_PASSWORD = "admin-pass-1234567"


def write_env(path, **values):
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")


def demo_tid():
    conn = db.connect_unchecked()
    try:
        return tenancy.by_public_id(conn, DEMO)["id"]
    finally:
        conn.close()


def set_stack(stack):
    conn = db.connect_unchecked()
    try:
        tenancy.set_voice_stack(conn.for_tenant(demo_tid()), stack)
    finally:
        conn.close()


def stack_now():
    conn = db.connect_unchecked()
    try:
        return tenancy.voice_stack(conn.for_tenant(demo_tid()))
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def service(monkeypatch):
    """Our voice service's /healthz, faked: healthy unless a test says otherwise. No network."""
    state = {"body": {"ok": True, "calls": 0, "sarvam": "ok", "credit": "ok"}, "asked": 0}

    def get(url, timeout):
        state["asked"] += 1
        assert url == URL + "/healthz" and timeout <= 2
        if state["body"] is None:
            raise httpx.ConnectError("down")
        status = state.get("status", 200)
        return httpx.Response(status, json=state["body"], request=httpx.Request("GET", url))

    monkeypatch.setattr(try_page.httpx, "get", get)
    monkeypatch.setitem(try_page._health, "at", float("-inf"))
    monkeypatch.setitem(try_page._health, "up", None)
    return state


@pytest.fixture
def client(isolated):
    with TestClient(app, headers=APP_HEADERS) as c:
        yield c


# --- the token ---------------------------------------------------------------------------------


def test_token_round_trip(isolated):
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET)
    token, call_id = call_token.issue("t-1", "pub-1", 180, now=1000)
    claims = call_token.verify(token, now=1030)
    assert claims == {
        "v": 1,
        "tid": "t-1",
        "public_id": "pub-1",
        "call_id": call_id,
        "exp": 1000 + call_token.TTL_SECONDS,
        "max_s": 180,
    }
    assert call_id.startswith("own-")
    assert call_token.issue("t-1", "pub-1", 180)[1] != call_id  # a new id for every call


def test_token_expires(isolated):
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET)
    token, _ = call_token.issue("t-1", "pub-1", 180, now=1000)
    with pytest.raises(call_token.BadToken, match="expired"):
        call_token.verify(token, now=1000 + call_token.TTL_SECONDS)


def test_token_from_another_secret_is_refused(isolated):
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET)
    token, _ = call_token.issue("t-1", "pub-1", 180)
    write_env(isolated, VOICE_TOKEN_SECRET="o" * 40)
    with pytest.raises(call_token.BadToken, match="signature"):
        call_token.verify(token)


def test_changed_payload_is_refused(isolated):
    """Pointing a token at another business breaks its signature."""
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET)
    mine, _ = call_token.issue("t-1", "pub-1", 180)
    other, _ = call_token.issue("t-2", "pub-2", 180)
    forged = other.split(".")[0] + "." + mine.split(".")[1]
    with pytest.raises(call_token.BadToken, match="signature"):
        call_token.verify(forged)


@pytest.mark.parametrize(
    "token", [None, "", "abc", "abc.", ".abc", "a.b.c", "abc.\u00e9", "\ud800.abc"]
)
def test_malformed_tokens_are_refused(isolated, token):
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET)
    with pytest.raises(call_token.BadToken):
        call_token.verify(token)


@pytest.mark.parametrize("secret", ["", "too-short"])
def test_no_tokens_without_a_long_secret(isolated, secret):
    write_env(isolated, VOICE_TOKEN_SECRET=secret)
    assert not call_token.configured()
    with pytest.raises(RuntimeError):
        call_token.issue("t-1", "pub-1", 180)
    with pytest.raises(call_token.BadToken, match="not configured"):
        call_token.verify("a.b")


# --- the setting -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "stack"), [(None, "vapi"), ("vapi", "vapi"), ("own", "own"), ("pipecat", "vapi")]
)
def test_missing_or_unknown_stack_means_vapi(client, value, stack):
    if value is not None:  # written straight to the table, as an old or broken row would be
        conn = db.connect_unchecked()
        try:
            with conn:
                conn.for_tenant(demo_tid()).execute(
                    "INSERT INTO voice_stacks (tenant_id, stack, updated_at) VALUES (?, ?, ?)",
                    (demo_tid(), value, db.stamp()),
                )
        finally:
            conn.close()
    assert stack_now() == stack


def test_unknown_stack_is_refused_in_code(client):
    conn = db.connect_unchecked()
    try:
        with pytest.raises(ValueError):
            tenancy.set_voice_stack(conn.for_tenant(demo_tid()), "pipecat")
    finally:
        conn.close()


# --- the try page ------------------------------------------------------------------------------


def test_own_stack_page_and_start_carry_url_and_token(client, isolated):
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET, VOICE_SERVICE_URL=URL + "/")
    set_stack("own")
    assert client.get(f"/api/try/{DEMO}").json()["voice"] == {"stack": "own"}
    r = client.post(f"/api/try/{DEMO}/start")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stack"] == "own" and body["url"] == URL and body["max_call_seconds"] == 180
    claims = call_token.verify(body["token"])
    assert claims["tid"] == demo_tid() and claims["public_id"] == DEMO and claims["max_s"] == 180


@pytest.mark.parametrize(
    "values",
    [
        {"VOICE_SERVICE_URL": URL},  # no secret
        {"VOICE_TOKEN_SECRET": SECRET},  # no URL
        {"VOICE_TOKEN_SECRET": "short", "VOICE_SERVICE_URL": URL},
    ],
)
def test_own_stack_not_set_up_means_no_voice(client, isolated, values):
    # Vapi is set up, but the business is on `own`: never fall back to Vapi silently.
    write_env(isolated, VAPI_PUBLIC_KEY="pk", VAPI_ASSISTANT_ID="asst-demo", **values)
    set_stack("own")
    assert client.get(f"/api/try/{DEMO}").json()["voice"] is None
    r = client.post(f"/api/try/{DEMO}/start")
    assert r.status_code == 503 and r.json()["code"] == "VOICE_NOT_CONFIGURED"


def test_caps_hold_on_the_own_stack(client, isolated):
    write_env(
        isolated, VOICE_TOKEN_SECRET=SECRET, VOICE_SERVICE_URL=URL, CALLS_PER_BUSINESS_PER_DAY=1
    )
    set_stack("own")
    assert client.post(f"/api/try/{DEMO}/start").status_code == 200
    r = client.post(f"/api/try/{DEMO}/start")
    assert r.status_code == 429 and r.json()["code"] == "MINUTES_USED_UP"
    assert "token" not in r.json()


def test_vapi_stack_gets_no_token(client, isolated):
    write_env(
        isolated,
        VAPI_PUBLIC_KEY="pk",
        VAPI_ASSISTANT_ID="asst-demo",
        VOICE_TOKEN_SECRET=SECRET,
        VOICE_SERVICE_URL=URL,
    )
    assert client.post(f"/api/try/{DEMO}/start").json() == {
        "stack": "vapi",
        "max_call_seconds": 180,
        "public_key": "pk",
        "assistant_id": "asst-demo",
    }
    assert "token" not in client.post(f"/api/try/{DEMO}/start").json()


# --- falling back to Vapi while our service is down (issue #86) --------------------------------


def own_with_vapi(isolated):
    write_env(
        isolated,
        VAPI_PUBLIC_KEY="pk",
        VAPI_ASSISTANT_ID="asst-demo",
        VOICE_TOKEN_SECRET=SECRET,
        VOICE_SERVICE_URL=URL,
    )
    set_stack("own")


@pytest.mark.parametrize("body", [None, {"ok": True, "calls": 1, "sarvam": "failing"}])
def test_calls_go_to_vapi_while_our_service_is_down(client, isolated, service, body):
    own_with_vapi(isolated)
    service["body"] = body  # unreachable, or Sarvam failing
    info = client.get(f"/api/try/{DEMO}").json()["voice"]
    assert info == {
        "stack": "vapi",
        "public_key": "pk",
        "assistant_id": "asst-demo",
        "fallback": True,
    }
    started = client.post(f"/api/try/{DEMO}/start").json()
    assert started["stack"] == "vapi" and started["assistant_id"] == "asst-demo"
    assert "token" not in started


def test_calls_come_back_to_our_stack_once_the_service_recovers(
    client, isolated, service, monkeypatch
):
    own_with_vapi(isolated)
    clock = [1000.0]
    monkeypatch.setattr(try_page.time, "monotonic", lambda: clock[0])
    service["body"] = {"ok": True, "calls": 0, "sarvam": "failing"}
    assert client.post(f"/api/try/{DEMO}/start").json()["stack"] == "vapi"
    service["body"] = {"ok": True, "calls": 0, "sarvam": "ok"}  # cleared by itself after 10 min
    assert client.post(f"/api/try/{DEMO}/start").json()["stack"] == "vapi"  # still cached
    clock[0] += try_page.HEALTH_TTL_S
    assert client.post(f"/api/try/{DEMO}/start").json()["stack"] == "own"


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, {"ok": False, "sarvam": "ok"}),  # answers, but says it isn't ok
        (200, ["not", "a", "dict"]),
        (503, {"ok": True, "sarvam": "ok"}),  # a non-200 never counts, whatever it says
    ],
)
def test_only_a_clear_ok_answer_counts_as_up(client, isolated, service, status, body):
    own_with_vapi(isolated)
    service.update(status=status, body=body)
    assert client.post(f"/api/try/{DEMO}/start").json()["stack"] == "vapi"


def test_an_outage_is_logged_once_not_per_call(client, isolated, service, monkeypatch, caplog):
    own_with_vapi(isolated)
    clock = [1000.0]
    monkeypatch.setattr(try_page.time, "monotonic", lambda: clock[0])
    client.post(f"/api/try/{DEMO}/start")  # healthy: the first answer sets the state
    service["body"] = None
    for _ in range(3):
        clock[0] += try_page.HEALTH_TTL_S
        client.post(f"/api/try/{DEMO}/start")
    downs = [r for r in caplog.records if "voice service unavailable" in r.getMessage()]
    assert len(downs) == 1


def test_low_credit_alone_keeps_our_stack(client, isolated, service):
    own_with_vapi(isolated)
    service["body"] = {"ok": True, "calls": 0, "sarvam": "ok", "credit": "low"}
    assert client.post(f"/api/try/{DEMO}/start").json()["stack"] == "own"


def test_no_vapi_to_fall_back_to_means_no_call(client, isolated, service):
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET, VOICE_SERVICE_URL=URL)
    set_stack("own")
    service["body"] = None
    assert client.get(f"/api/try/{DEMO}").json()["voice"] is None
    assert client.post(f"/api/try/{DEMO}/start").json()["code"] == "VOICE_NOT_CONFIGURED"


def test_the_service_is_asked_at_most_every_30_seconds(client, isolated, service):
    own_with_vapi(isolated)
    for _ in range(3):
        client.post(f"/api/try/{DEMO}/start")
    assert service["asked"] == 1


def test_admin_sees_the_voice_service_status(admin, isolated, service):
    assert admin.get("/api/admin/voice-status").json() == {"configured": False}
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET, VOICE_SERVICE_URL=URL)
    service["body"] = {"ok": True, "calls": 2, "sarvam": "failing", "credit": "low"}
    assert admin.get("/api/admin/voice-status").json() == {
        "configured": True,
        "reachable": True,
        "sarvam": "failing",
        "credit": "low",
        "calls": 2,
    }
    try_page._health["at"] = float("-inf")
    service["body"] = None
    status = admin.get("/api/admin/voice-status").json()
    assert status["reachable"] is False and status["sarvam"] == "unknown"


def test_voice_status_needs_the_admin_login(client):
    assert client.get("/api/admin/voice-status").status_code == 401


# --- the admin switch --------------------------------------------------------------------------


@pytest.fixture
def admin(isolated, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PASSWORD)
    from src.accounts import service

    service._admin_failures.clear()
    service._admin_all_failures.clear()
    with TestClient(app, headers=APP_HEADERS) as c:
        assert c.post("/api/admin/login", json={"password": ADMIN_PASSWORD}).status_code == 200
        yield c


def test_admin_switches_the_stack_and_back(admin, isolated):
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET, VOICE_SERVICE_URL=URL)
    tid = demo_tid()
    assert admin.get(f"/api/admin/businesses/{tid}").json()["voice_stack"] == "vapi"
    r = admin.put(f"/api/admin/businesses/{tid}/voice-stack", json={"voice_stack": "own"})
    assert r.status_code == 200 and r.json() == {"voice_stack": "own"}
    assert stack_now() == "own"
    assert admin.get(f"/api/admin/businesses/{tid}").json()["voice_stack"] == "own"
    admin.put(f"/api/admin/businesses/{tid}/voice-stack", json={"voice_stack": "vapi"})
    assert stack_now() == "vapi"


@pytest.mark.parametrize("values", [{}, {"VOICE_SERVICE_URL": URL}, {"VOICE_TOKEN_SECRET": SECRET}])
def test_admin_cant_pick_own_before_it_is_set_up(admin, isolated, values):
    write_env(isolated, **values)
    tid = demo_tid()
    r = admin.put(f"/api/admin/businesses/{tid}/voice-stack", json={"voice_stack": "own"})
    assert r.status_code == 503 and r.json()["code"] == "VOICE_NOT_CONFIGURED"
    assert stack_now() == "vapi"
    r = admin.put(f"/api/admin/businesses/{tid}/voice-stack", json={"voice_stack": "vapi"})
    assert r.status_code == 200  # moving back always works


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://voice.example.test", True),
        ("http://localhost:7861", True),
        ("http://127.0.0.1:7861", True),
        ("http://voice.example.test", False),  # an https page can't call it
        ("voice.example.test", False),
        ("ftp://voice.example.test", False),
        ("https://", False),
    ],
)
def test_only_a_safe_voice_service_address_counts_as_set_up(isolated, url, ok):
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET, VOICE_SERVICE_URL=url)
    assert try_page.own_stack_ready() is ok


def test_an_unsafe_address_never_uses_up_a_call(client, isolated):
    write_env(isolated, VOICE_TOKEN_SECRET=SECRET, VOICE_SERVICE_URL="http://voice.example.test")
    set_stack("own")
    r = client.post(f"/api/try/{DEMO}/start")
    assert r.status_code == 503 and r.json()["code"] == "VOICE_NOT_CONFIGURED"
    conn = db.connect_unchecked()
    try:
        n = conn.execute("SELECT COUNT(*) FROM events WHERE type = 'web_call_started'").fetchone()[
            0
        ]
    finally:
        conn.close()
    assert n == 0


def test_admin_switch_refuses_bad_input(admin):
    tid = demo_tid()
    r = admin.put(f"/api/admin/businesses/{tid}/voice-stack", json={"voice_stack": "pipecat"})
    assert r.status_code == 422
    r = admin.put("/api/admin/businesses/nope/voice-stack", json={"voice_stack": "own"})
    assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND"
    assert stack_now() == "vapi"


def test_only_the_admin_can_switch(owner):
    r = owner.put(f"/api/admin/businesses/{demo_tid()}/voice-stack", json={"voice_stack": "own"})
    assert r.status_code == 401
    assert stack_now() == "vapi"


def test_an_owner_settings_save_keeps_the_stack(owner):
    set_stack("own")
    body = {**current(owner), "voice_stack": "vapi"}  # an owner can't pick it, even by sending it
    assert owner.put("/api/settings", json=body).status_code == 200
    assert stack_now() == "own"


def test_a_settings_save_started_before_the_switch_keeps_it(owner):
    """The race from the #93 review: an owner's save loads the settings, the team switches, then
    the save writes the settings it loaded. The switch must survive, and the owner's change too."""
    conn = db.connect_unchecked()
    try:
        scoped = conn.for_tenant(demo_tid())
        s = cs.load(scoped)  # the owner's save has read the settings
        set_stack("own")  # the team switches meanwhile
        s["name"] = "Renamed Clinic"
        cs.save(scoped, s)  # the owner's save finishes
        assert cs.load(scoped)["name"] == "Renamed Clinic"
    finally:
        conn.close()
    assert stack_now() == "own"
