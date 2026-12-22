"""One call on our own voice stack, without any sound: tools, tenant scope and the guard's follow-up."""

import time

import pytest

from src.agents import voice_call
from src.agents.voice_call import UnknownBusiness, VoiceCall
from src.channels.whatsapp import alerts
from src.core import tenancy
from src.orders import catalog
from src.safety.guard import TOOL_FOR

CALLER = {"name": "Test Caller", "phone": "9000000001"}


def inbox(conn):
    q = "SELECT kind, reason, urgent, call_id FROM inbox WHERE tenant_id = ? ORDER BY id"
    return [tuple(r) for r in conn.execute(q, (conn.tid,)).fetchall()]


@pytest.fixture
def call(conn):
    return VoiceCall("demo-clinic", call_id="own-1")


def test_it_knows_its_business(call, conn):
    assert call.tenant_id == conn.tid
    assert "{" not in call.greeting and call.greeting
    names = {f["name"] for f in call.schemas}
    assert {"book", "find_slots", "end_call"} <= names and "create_order" not in names


def test_a_wholesaler_gets_its_own_tools_and_catalogue(conn):
    catalog.add(conn.for_tenant(tenancy.demo_id(conn, "wholesale")), "Cotton roll", "100 g", 5800)
    shop = VoiceCall("demo-wholesale")
    names = {f["name"] for f in shop.schemas}
    assert "create_order" in names and "book" not in names
    assert shop.guard.selling and shop.guard.catalogue == ["Cotton roll", "100 g"]
    assert shop.run_tool("t1", "book", CALLER).startswith("Unknown tool")


def test_a_product_can_be_named_the_way_our_tools_write_it(conn):
    shop = conn.for_tenant(tenancy.demo_id(conn, "wholesale"))
    made = catalog.add(shop, "Paracetamol 500 mg tablets", "Strip of 10", 1800)
    assert catalog.find(shop, "Paracetamol 500 mg tablets, Strip of 10")["id"] == made["id"]
    for wrong in ("Paracetamol 500 mg tablets, Strip of 15", "Paracetamol 500 mg"):
        with pytest.raises(catalog.CatalogError):
            catalog.find(shop, wrong)


def test_a_shortened_product_name_may_be_said_but_not_advised(conn):
    shop = conn.for_tenant(tenancy.demo_id(conn, "wholesale"))
    catalog.add(shop, "Paracetamol 500 mg tablets", "Strip of 10", 1800)
    guard = VoiceCall("demo-wholesale").guard
    assert not guard.check("Paracetamol 500 mg की 10 strips, सही है?").blocked
    for advice in (
        "बुखार में Paracetamol 500 mg ले लीजिए।",
        "Paracetamol 500 mg दिन में दो बार दीजिए।",
        "Paracetamol 650 mg की 10 strips, सही है?",
        "Ibuprofen 400 mg भी है।",
    ):
        assert guard.check(advice).blocked, advice


def test_an_unknown_business_is_refused(conn):
    with pytest.raises(UnknownBusiness):
        VoiceCall("no-such-business")


def test_a_booking_is_saved_and_proves_the_claim(call, conn):
    said = "आपका appointment book हो गया है।"
    assert call.guard.check(said).blocked
    result = call.run_tool("t1", "book", {**CALLER, "date": "2026-10-28", "time": "17:00"})
    assert result.startswith("BOOKED")
    assert not call.guard.check(said).blocked
    row = conn.execute(
        "SELECT source, call_id FROM bookings WHERE tenant_id = ?", (conn.tid,)
    ).fetchone()
    assert tuple(row) == ("phone", "own-1")


def test_advice_is_reported_once(call, conn):
    call.report_advice()
    call.report_advice()
    assert inbox(conn) == [("escalation", "grey_zone", 1, "own-1")]


def test_an_unfinished_request_reaches_a_person(call, conn):
    assert call.request_callback("booked") is True
    assert inbox(conn) == [("callback", "failover", 1, "own-1")]


def saved(conn):
    q = "SELECT * FROM calls WHERE tenant_id = ? AND id = 'own-1'"
    return conn.execute(q, (conn.tid,)).fetchone()


def said(role, text):
    return {"role": role, "content": text}


def test_a_finished_call_is_on_the_record_like_a_vapi_call(call, conn):
    call.start()
    call.run_tool("t1", "book", {**CALLER, "date": "2026-10-28", "time": "17:00"})
    messages = [
        said("assistant", "नमस्ते।"),
        said("user", "कल का appointment चाहिए"),
        {"role": "assistant", "tool_calls": [{"id": "t1"}], "content": None},
        {"role": "tool", "tool_call_id": "t1", "content": "BOOKED, booking number 1"},
        said("user", VoiceCall.correction("booked")),
        said("user", voice_call.EMPTY_REPLY),
        said("assistant", "आपका appointment book हो गया है।"),
    ]
    assert call.finish(messages, "customer-ended-call") == "booked"
    row = saved(conn)
    assert row["transcript"] == (
        "AI: नमस्ते।\nUser: कल का appointment चाहिए\nAI: आपका appointment book हो गया है।"
    )
    assert row["ended_reason"] == "customer-ended-call" and row["ended_at"]
    assert (row["booked"], row["safety_review"]) == (1, 0)
    call.finish(messages, "customer-ended-call")  # a second save is counted once
    q = "SELECT COUNT(*) FROM events WHERE tenant_id = ? AND type = 'call_ended'"
    assert conn.execute(q, (conn.tid,)).fetchone()[0] == 1


def test_the_after_call_scan_still_runs(call, conn):
    call.finish([said("assistant", "आप Crocin ले लीजिए।"), said("user", "ठीक है")], "x")
    assert saved(conn)["safety_review"] == 1


def test_a_caller_who_said_nothing_hung_up(call, conn):
    assert call.finish([said("assistant", "नमस्ते।")], "customer-ended-call") == "hung_up"


def test_a_repeated_tool_call_changes_nothing(call, conn):
    args = {**CALLER, "date": "2026-10-28", "time": "17:00"}
    first = call.run_tool("t1", "book", args)
    assert call.run_tool("t1", "book", args) == first
    q = "SELECT COUNT(*) FROM bookings WHERE tenant_id = ?"
    assert conn.execute(q, (conn.tid,)).fetchone()[0] == 1


def test_an_emergency_alerts_the_owner_once(call, conn, monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "alert_for_inbox", lambda c, item: sent.append((c.tid, item)))
    args = {"category": "red_flag", "summary": "bleeding", **CALLER}
    call.run_tool("t1", "escalate", args)
    call.run_tool("t1", "escalate", args)
    voice_call._alerts.submit(lambda: None).result(5)
    for _ in range(50):
        if sent:
            break
        time.sleep(0.05)
    assert [tid for tid, _ in sent] == [conn.tid]


def test_a_failed_alert_never_breaks_the_call(call, conn, monkeypatch):
    def broken(c, item):
        raise RuntimeError("WhatsApp is down")

    monkeypatch.setattr(alerts, "alert_for_inbox", broken)
    assert call.run_tool("t1", "escalate", {"category": "red_flag"}).startswith("ESCALATED")


def test_the_correction_names_the_tool_and_has_no_digits():
    for claim, tool in TOOL_FOR.items():
        note = VoiceCall.correction(claim)
        assert tool in note and not any(c.isdigit() for c in note)
