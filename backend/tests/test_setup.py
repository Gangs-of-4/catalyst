import httpx
import pytest


@pytest.fixture
def client(owner):
    return owner


def current(client):
    s = client.get("/api/settings").json()["settings"]
    return {
        k: s[k]
        for k in (
            "name",
            "city",
            "address",
            "landmark",
            "sessions",
            "closed_weekdays",
            "slot_min",
            "doctors",
            "services",
            "faqs",
            "red_flags",
            "emergency_instruction",
            "whatsapp_numbers",
            "voice",
        )
    }


def test_save_without_agent_says_so(client):
    body = {**current(client), "name": "Muskaan Dental Care", "whatsapp_numbers": ["98765 43210"]}
    r = client.put("/api/settings", json=body).json()
    assert r["settings"]["name"] == "Muskaan Dental Care"
    assert r["settings"]["whatsapp_numbers"] == ["+919876543210"]
    assert "isn't set up" in r["agent"]


def test_save_syncs_agent_and_reports_error(client, isolated, monkeypatch):
    isolated.write_text(
        "VAPI_PRIVATE_KEY=k\nVAPI_ASSISTANT_ID=a1\nPUBLIC_URL=https://x.trycloudflare.com\n"
        "CATALYST_TOOL_SECRET=s\n",
        encoding="utf-8",
    )
    calls = []

    def fake(method, url, json=None, **kw):
        calls.append((method, url, json))
        return httpx.Response(200, json={"id": "a1"}, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "request", fake)
    r = client.put("/api/settings", json={**current(client), "voice": "male"}).json()
    assert r["agent"] == "Agent updated (a1)."
    method, url, payload = calls[-1]
    assert (method, url) == ("PATCH", "https://api.vapi.ai/assistant/a1")
    assert payload["voice"]["voiceId"] == "hi-IN-MadhurNeural"

    monkeypatch.setattr(
        httpx,
        "request",
        lambda m, u, **k: httpx.Response(
            400, text='{"message":"bad voice"}', request=httpx.Request(m, u)
        ),
    )
    r = client.put("/api/settings", json=current(client)).json()
    assert "failed" in r["agent"] and "bad voice" in r["agent"]


@pytest.mark.parametrize(
    "change, message",
    [
        ({"sessions": [["14:00", "10:00"]]}, "start before end"),
        ({"whatsapp_numbers": ["12345"]}, "not a 10-digit"),
        ({"doctors": []}, ""),
    ],
)
def test_validation_is_readable(client, change, message):
    r = client.put("/api/settings", json={**current(client), **change})
    assert (
        r.status_code == 422
        and isinstance(r.json()["detail"], str)
        and message in r.json()["detail"]
    )


def test_new_doctor_gets_stable_id_and_old_ids_kept(client):
    body = current(client)
    body["doctors"] = body["doctors"] + [{"id": None, "name": "Dr. Meera Joshi"}]
    docs = client.put("/api/settings", json=body).json()["settings"]["doctors"]
    assert [d["id"] for d in docs] == ["dr-a", "dr-b", "dr-meera-joshi"]


def test_cannot_remove_doctor_with_upcoming_bookings(client):
    body = current(client)
    body["doctors"] = [d for d in body["doctors"] if d["id"] != "dr-a"]
    r = client.put("/api/settings", json=body)
    assert r.status_code == 422 and "upcoming booking" in r.json()["detail"]


def test_leave_add_and_remove(client):
    r = client.post("/api/settings/blocks", json={"date": "2026-10-28", "doctor_id": "dr-b"}).json()
    assert len(r["blocks"]) == 1 and "Dr. Vikram Saxena" in r["blocks"][0]["label"] and r["note"]
    r = client.delete(f"/api/settings/blocks/{r['blocks'][0]['id']}").json()
    assert r["blocks"] == []
    assert client.post("/api/settings/blocks", json={"date": "2026-01-01"}).status_code == 422


def test_agent_name_and_greeting_in_settings(client):
    body = {
        **current(client),
        "agent_name": "Priya",
        "custom_greeting": "Namaste, Sharma Clinic me aapka swagat hai.",
    }
    r = client.put("/api/settings", json=body)
    assert r.status_code == 200
    res = r.json()
    assert res["settings"]["agent_name"] == "Priya"
    assert res["settings"]["custom_greeting"] == "Namaste, Sharma Clinic me aapka swagat hai."


def test_owner_whatsapp_update(client):
    # Wrong password
    r = client.post(
        "/api/settings/owner-whatsapp",
        json={"new_whatsapp": "9876543211", "password": "wrong-password"},
    )
    assert r.status_code == 401
    assert r.json()["code"] == "UNAUTHENTICATED"

    # Invalid phone
    r = client.post(
        "/api/settings/owner-whatsapp",
        json={"new_whatsapp": "123", "password": "demo-pass-123"},
    )
    assert r.status_code == 422

    # Success (owner fixture password is demo-pass-123)
    r = client.post(
        "/api/settings/owner-whatsapp",
        json={"new_whatsapp": "9876543211", "password": "demo-pass-123"},
    )
    assert r.status_code == 200
    assert r.json()["owner_whatsapp"] == "+919876543211"

    # Reflected in get_settings
    settings = client.get("/api/settings").json()
    assert settings["owner_whatsapp"] == "+919876543211"


def test_the_old_owner_phone_loses_alerts_and_commands(client, conn):
    from src.channels.whatsapp import alerts
    from src.core import settings as cs
    from src.core import tenancy

    def change(number):
        body = {"new_whatsapp": number, "password": "demo-pass-123"}
        assert client.post("/api/settings/owner-whatsapp", json=body).status_code == 200

    change("9000000201")
    body = {**current(client), "whatsapp_numbers": ["9000000201", "9000000209"]}
    assert client.put("/api/settings", json=body).status_code == 200
    change("9000000202")
    assert alerts.recipients(conn, cs.load(conn)) == ["+919000000202", "+919000000209"]
    assert tenancy.for_sender(conn, "+919000000201") is None
    assert tenancy.for_sender(conn, "+919000000202") == conn.tid
    assert client.get("/api/settings").json()["settings"]["whatsapp_numbers"] == [
        "+919000000202",
        "+919000000209",
    ]


def test_the_owner_gets_alerts_even_if_not_listed(client, conn):
    from src.channels.whatsapp import alerts
    from src.core import settings as cs

    body = {"new_whatsapp": "9000000202", "password": "demo-pass-123"}
    client.post("/api/settings/owner-whatsapp", json=body)
    client.put("/api/settings", json={**current(client), "whatsapp_numbers": []})
    assert alerts.recipients(conn, cs.load(conn)) == ["+919000000202"]


def test_overlapping_opening_hours_are_refused(client):
    overlap = {**current(client), "sessions": [["10:00", "18:00"], ["17:15", "20:00"]]}
    r = client.put("/api/settings", json=overlap)
    assert r.status_code == 422 and "overlap" in r.json()["detail"]
    touching = {**current(client), "sessions": [["14:00", "20:00"], ["10:00", "14:00"]]}
    assert client.put("/api/settings", json=touching).status_code == 200


def test_changing_the_slot_length_remembers_the_old_one(client):
    before = current(client)["slot_min"]
    client.put("/api/settings", json={**current(client), "slot_min": before})
    assert "slot_changes" not in client.get("/api/settings").json()["settings"]
    client.put("/api/settings", json={**current(client), "slot_min": before * 2})
    ((_, old),) = client.get("/api/settings").json()["settings"]["slot_changes"]
    assert old == before


def test_a_doctor_with_a_waiting_patient_cant_be_removed(client, conn):
    from src.booking import service as bk
    from src.core import config
    from src.core import settings as cs

    more = [*current(client)["doctors"], {"name": "Dr. Third"}]
    assert client.put("/api/settings", json={**current(client), "doctors": more}).status_code == 200
    s, today = cs.load(conn), config.now().date()
    gone = s["doctors"][-1]["id"]
    free = bk.free_slots(conn, s, today, gone)[0].time
    bid = bk.book(conn, s, gone, today, free, "A", None, "walk_in")
    bk.set_status(conn, bid, "arrived")
    fewer = {**current(client), "doctors": current(client)["doctors"][:-1]}
    assert client.put("/api/settings", json=fewer).status_code == 422
    bk.set_status(conn, bid, "done")
    assert client.put("/api/settings", json=fewer).status_code == 200
    day = client.get("/api/desk/day", params={"date": today.isoformat()}).json()
    assert [b["id"] for b in day["stray"]] == [bid], "the past visit still shows"
