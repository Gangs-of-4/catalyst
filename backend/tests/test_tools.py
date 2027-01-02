"""The voice agent's callback tool, and what a tool that fails leaves behind."""

from datetime import date, datetime

import pytest

from src.agents import tools
from src.booking import service as bk
from src.core import config
from src.core import settings as cs

TODAY = date(2026, 10, 27)  # Tuesday


def _ctx(conn):
    return tools.Ctx(conn=conn, settings=cs.load(conn), call_id="tools-call")


@pytest.mark.parametrize(
    "said, urgent",
    [
        (True, 1),
        ("true", 1),
        ("yes", 1),
        (False, 0),
        ("false", 0),
        ("False", 0),
        ("no", 0),
        (None, 0),
    ],
)
def test_urgent_sent_as_text_is_understood(conn, said, urgent):
    args = {"name": "Test Caller", "phone": "9000000001", "reason": "other", "urgent": said}
    result = tools.run(_ctx(conn), "create_callback", args)
    assert ("very soon" in result) == bool(urgent)
    row = conn.execute("SELECT urgent FROM inbox WHERE tenant_id = ?", (conn.tid,)).fetchone()
    assert bool(row["urgent"]) == bool(urgent)


@pytest.mark.parametrize(
    "day, hour, today",
    [(27, 9, True), (27, 15, True), (27, 21, False), (25, 11, False)],  # the 25th is a Sunday
)
def test_a_callback_is_promised_today_only_while_the_clinic_can_still_call(
    conn, monkeypatch, day, hour, today
):
    now = datetime(2026, 10, day, hour, 0, tzinfo=config.IST)
    monkeypatch.setattr(config, "now", lambda: now)
    args = {"name": "Test Caller", "phone": "9000000001", "reason": "other"}
    result = tools.run(_ctx(conn), "create_callback", args)
    assert result.startswith("Callback logged")
    assert ("today during" in result) == today and ("next open" in result) != today


def test_no_callback_is_promised_on_a_holiday(conn):
    bk.add_block(conn, TODAY, "holiday", "whatsapp")
    args = {"name": "Test Caller", "phone": "9000000001", "reason": "other"}
    assert "next open" in tools.run(_ctx(conn), "create_callback", args)


def test_a_failed_tool_leaves_nothing_half_written(conn, raw, monkeypatch):
    def breaks_midway(ctx, args):
        ctx.conn.execute(
            "INSERT INTO bookings (tenant_id, resource_id, date, time, status, source, name,"
            " created_at, updated_at) VALUES (?, 'dr-a', '2026-10-28', '17:00', 'booked', 'phone',"
            " 'X', 't', 't')",
            (ctx.conn.tid,),
        )
        raise RuntimeError("boom")

    monkeypatch.setitem(tools.HANDLERS, "book", breaks_midway)
    assert tools.run_once(_ctx(conn), "tc-half", "book", {}) == tools.FAILOVER
    assert raw.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0
    saved = raw.execute("SELECT result FROM tool_calls WHERE id = 'tc-half'").fetchone()
    assert saved["result"] == tools.FAILOVER
