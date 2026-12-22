"""A caller who says "kal shaam" without an hour is offered evening slots, not the day's first ones
(issue #77). The demo clinic is open 10 AM to 2 PM and 5 PM to 8 PM; the clock is Tue 27 Oct, 9 AM.
"""

import pytest

from src.agents import tools
from src.booking import service as bk
from src.booking.when import parse_date
from src.core import config


@pytest.fixture
def ask(conn, settings):
    ctx = tools.Ctx(conn=conn, settings=settings)
    return lambda **args: tools.run(ctx, "find_slots", args)


@pytest.mark.parametrize(
    "args",
    [
        {"date": "kal", "time": "shaam"},
        {"date": "कल", "time": "शाम को"},
        {"date": "kal shaam"},
        {"date": "tomorrow", "time": "evening"},
    ],
)
def test_evening_offers_only_evening_slots(ask, args):
    out = ask(**args)
    assert "Wednesday, 28 October 2026: 5 PM" in out
    assert " AM" not in out and "No evening" not in out


def test_morning_and_afternoon(ask):
    assert ": 10 AM" in ask(date="kal", time="subah")
    assert ": 12 PM" in ask(date="kal", time="dopahar")


def test_an_hour_still_wins(ask):
    out = ask(date="kal", time="shaam 6 baje")
    assert "6 PM" in out and "No evening" not in out


def test_full_evening_says_so_and_offers_the_nearest(ask, conn, settings):
    day = parse_date("kal", config.now().date())
    for slot in bk.free_slots(conn, settings, day):
        if slot.time >= "16:00":
            bk.book(
                conn, settings, slot.resource_id, day, slot.time, "Caller", "+910000000001", "phone"
            )
    out = ask(date="kal", time="shaam")
    assert "No evening slot is free on Wednesday, 28 October 2026" in out
    assert "1:30 PM" in out and ": 10 AM" not in out


def test_book_still_needs_an_exact_time(conn, settings):
    ctx = tools.Ctx(conn=conn, settings=settings)
    args = {"name": "Caller", "phone": "9000000001", "date": "kal", "time": "shaam"}
    assert not tools.run(ctx, "book", args).startswith("BOOKED")
    count = conn.execute("SELECT COUNT(*) FROM bookings WHERE tenant_id = ?", (conn.tid,))
    assert count.fetchone()[0] == 0
