from datetime import date

import pytest

from src.booking.when import (
    parse_date,
    parse_part_of_day,
    parse_time,
    spoken_date,
    spoken_time,
)

TODAY = date(2026, 10, 27)  # Tuesday


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2026-10-30", date(2026, 10, 30)),
        ("today", TODAY),
        ("aaj", TODAY),
        ("आज शाम", TODAY),
        ("tomorrow", date(2026, 10, 28)),
        ("kal shaam 5 baje", date(2026, 10, 28)),
        ("कल", date(2026, 10, 28)),
        ("day after tomorrow", date(2026, 10, 29)),
        ("parso subah", date(2026, 10, 29)),
        ("परसों", date(2026, 10, 29)),
        ("Monday", date(2026, 11, 2)),
        ("somvar", date(2026, 11, 2)),
        ("सोमवार", date(2026, 11, 2)),
        ("shukravar ko", date(2026, 10, 30)),
        ("शुक्रवार", date(2026, 10, 30)),
        ("guruvaar", date(2026, 10, 29)),
        ("Tuesday", TODAY),
        ("next Tuesday", date(2026, 11, 3)),
        ("agle mangalvar", date(2026, 11, 3)),
        ("28 Oct", date(2026, 10, 28)),
        ("Nov 3", date(2026, 11, 3)),
        ("3rd November", date(2026, 11, 3)),
        ("28/10", date(2026, 10, 28)),
        ("5/1", date(2027, 1, 5)),  # already past this year -> next year
        ("२८ अक्टूबर", date(2026, 10, 28)),
        ("sun lo, kal aana hai", date(2026, 10, 28)),  # "sun" (listen) is not Sunday
    ],
)
def test_parse_date(text, expected):
    assert parse_date(text, TODAY) == expected


@pytest.mark.parametrize("text", ["", "kabhi bhi", "31/02"])
def test_parse_date_none(text):
    assert parse_date(text, TODAY) is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("5 baje", "17:00"),
        ("5 pm", "17:00"),
        ("5pm", "17:00"),
        ("17:00", "17:00"),
        ("shaam 5", "17:00"),
        ("subah 10", "10:00"),
        ("subah 10 baje", "10:00"),
        ("dopahar 2", "14:00"),
        ("dopahar 12 baje", "12:00"),
        ("saade 5", "17:30"),
        ("saade 10 baje subah", "10:30"),
        ("sawa 5", "17:15"),
        ("paune 5", "16:45"),
        ("10 am", "10:00"),
        ("11", "11:00"),
        ("1:30", "13:30"),
        ("6:30 pm", "18:30"),
        ("शाम ५ बजे", "17:00"),
        ("साढ़े पाँच बजे", "17:30"),
        ("raat 8 baje", "20:00"),
        ("paanch baje", "17:00"),
        ("evening 7", "19:00"),
        ("dedh baje", "13:30"),
    ],
)
def test_parse_time(text, expected):
    assert parse_time(text) == expected


@pytest.mark.parametrize("text", ["", "jaldi", "book kar do"])
def test_parse_time_none(text):
    assert parse_time(text) is None


def test_spoken_format():
    assert spoken_date(date(2026, 10, 28)) == "Wednesday, 28 October 2026"
    assert spoken_time("17:30") == "5:30 PM"
    assert spoken_time("10:00") == "10 AM"
    assert spoken_time("12:00") == "12 PM"


@pytest.mark.parametrize(
    "text, name",
    [
        ("shaam", "evening"),
        ("kal shaam ko", "evening"),
        ("शाम", "evening"),
        ("subah", "morning"),
        ("दोपहर", "afternoon"),
        ("raat", "night"),
    ],
)
def test_part_of_day_without_an_hour(text, name):
    assert parse_part_of_day(text)[0] == name
    assert parse_time(text) is None  # never an exact time: booking must still ask for one


@pytest.mark.parametrize("text", [None, "", "kal", "jaldi"])
def test_no_part_of_day(text):
    assert parse_part_of_day(text) is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("25 Oct 2026", date(2026, 10, 25)),  # the year said, even if past: the tool says so
        ("Oct 30 2026", date(2026, 10, 30)),
        ("5 January 2027", date(2027, 1, 5)),
        ("26 October", date(2026, 10, 26)),  # yesterday, not next year
        ("aaj nahi kal", date(2026, 10, 28)),
        ("aaj nahi, parso", date(2026, 10, 29)),
        ("आज नहीं कल", date(2026, 10, 28)),
        ("kal nahi 30 oct", date(2026, 10, 30)),
        ("kal nahi aaungi", date(2026, 10, 28)),
        ("aaj se 3 din baad", date(2026, 10, 30)),
        ("teen din baad", date(2026, 10, 30)),
        ("3 दिन बाद", date(2026, 10, 30)),
        ("after 2 days", date(2026, 10, 29)),
    ],
)
def test_the_day_that_was_meant(text, expected):
    assert parse_date(text, TODAY) == expected


def test_days_around_new_year():
    assert parse_date("28 Dec", date(2027, 1, 2)) == date(2026, 12, 28)  # last week, not in a year
    assert parse_date("5 Jan", date(2026, 12, 30)) == date(2027, 1, 5)
    assert parse_date("29 Feb", date(2028, 1, 10)) == date(2028, 2, 29)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("5 bajkar 30 minute", "17:30"),
        ("5 baj ke 5 minute", "17:05"),
        ("5 बजकर 30 मिनट", "17:30"),
        ("5 30", "17:30"),
        ("5 30 pm", "17:30"),
        ("half past 5", "17:30"),
        ("quarter to 5", "16:45"),
        ("kal paanch baje ka kar do", "17:00"),
        ("kar do paanch baje", "17:00"),
        ("2026-10-28T17:00:00+05:30", "17:00"),
        ("paanch bajkar tees minute", None),  # minutes not understood: ask, don't round
        ("2026-10-28", None),
    ],
)
def test_the_time_that_was_meant(text, expected):
    assert parse_time(text) == expected
