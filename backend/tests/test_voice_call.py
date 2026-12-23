"""One call on our own voice stack, without any sound: tools, tenant scope and the guard's follow-up."""

import pytest

from src.agents.voice_call import UnknownBusiness, VoiceCall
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


def test_the_correction_names_the_tool_and_has_no_digits():
    for claim, tool in TOOL_FOR.items():
        note = VoiceCall.correction(claim)
        assert tool in note and not any(c.isdigit() for c in note)
