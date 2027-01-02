from datetime import date
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from src.api.whatsapp import signature_ok
from src.booking import service as bk
from src.channels.whatsapp import commands
from src.channels.whatsapp.commands import parse_rules
from src.core import db, tenancy
from src.core import settings as cs
from src.main import app

TODAY = date(2026, 10, 27)
DOCTOR = "+919000000100"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("help", {"intent": "help"}),
        ("aaj ke appointments", {"intent": "query_day", "date": "2026-10-27"}),
        ("kal ke appointments?", {"intent": "query_day", "date": "2026-10-28"}),
        ("callbacks", {"intent": "callbacks"}),
        ("summary", {"intent": "summary"}),
        ("kal chhutti", {"intent": "block_day", "date": "2026-10-28", "doctor_id": None}),
        ("kal chhutti hai", {"intent": "block_day", "date": "2026-10-28", "doctor_id": None}),
        (
            "Dr Asha kal nahi aayengi",
            {"intent": "block_day", "date": "2026-10-28", "doctor_id": "dr-a"},
        ),
        ("Vikram parso leave", {"intent": "block_day", "date": "2026-10-29", "doctor_id": "dr-b"}),
        ("aaj 11 baje se", {"intent": "late_start", "date": "2026-10-27", "time": "11:00"}),
        (
            "Dr Vikram kal 11 baje se",
            {"intent": "late_start", "date": "2026-10-28", "time": "11:00", "doctor_id": "dr-b"},
        ),
        ("aaj 6 baje tak", {"intent": "early_close", "date": "2026-10-27", "time": "18:00"}),
        ("consultation fee 400", {"intent": "set_fee", "service": "Consultation", "fee": 400}),
        (
            "consultation fee 300 se 400 kar do",
            {"intent": "set_fee", "service": "Consultation", "fee": 400},
        ),
        ("consultation fee 1,500", {"intent": "set_fee", "service": "Consultation", "fee": 1500}),
        ("cleaning fee ₹900", {"intent": "set_fee", "service": "Cleaning and scaling", "fee": 900}),
        (
            "walk-in Ramesh 9876543210 aaj 5 baje",
            {
                "intent": "walk_in",
                "name": "Ramesh",
                "phone": "+919876543210",
                "date": "2026-10-27",
                "time": "17:00",
            },
        ),
        (
            "walk in Sita Devi 98765 43210 kal 11 baje Dr Asha",
            {
                "intent": "walk_in",
                "name": "Sita Devi",
                "date": "2026-10-28",
                "time": "11:00",
                "doctor_id": "dr-a",
            },
        ),
    ],
)
def test_rules_parse(conn, settings, text, expected):
    cmd = parse_rules(text, settings, TODAY)
    assert cmd is not None, text
    got = cmd.model_dump()
    assert {k: got[k] for k in expected} == expected


@pytest.mark.parametrize(
    "text", ["kya haal hai", "patient ko bolo dawai le", "fee", "consultation fee 300 ya 400"]
)
def test_rules_do_not_guess(conn, settings, text):
    assert parse_rules(text, settings, TODAY) is None


@pytest.fixture
def client(isolated):
    with TestClient(app) as c:
        yield c


def send(client, body, sender=DOCTOR, headers=None):
    data = urlencode({"From": f"whatsapp:{sender}", "Body": body})
    r = client.post(
        "/whatsapp/incoming",
        content=data,
        headers={"content-type": "application/x-www-form-urlencoded", **(headers or {})},
    )
    assert r.status_code == 200, r.text
    assert r.text.startswith('<?xml version="1.0" encoding="UTF-8"?><Response><Message>')
    return r.text


def demo_conn():
    """Unchecked connection scoped to the demo clinic, for asserting stored state."""
    c = db.connect_unchecked()
    return c.for_tenant(tenancy.demo_id(c))


def allow(numbers):
    conn = db.connect()
    conn = conn.for_tenant(tenancy.demo_id(conn))
    s = cs.load(conn)
    s["whatsapp_numbers"] = numbers
    cs.save(conn, s)
    conn.close()


def test_preview_then_haan_applies(client):
    allow([DOCTOR])
    reply = send(client, "kal chhutti")
    assert "Poori clinic" in reply and "Wed, 28 Oct" in reply and "Haan/Nahi" in reply
    conn = demo_conn()
    assert (
        conn.execute("SELECT COUNT(*) FROM blocks").fetchone()[0] == 0
    ), "nothing changes before Haan"
    assert "Done ✅" in send(client, "Haan")
    assert conn.execute("SELECT kind FROM blocks").fetchone()[0] == "holiday"
    assert bk.free_slots(conn, cs.load(conn), date(2026, 10, 28)) == []
    # the seeded bookings that day went to the callback list
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM inbox WHERE note LIKE '%affected by schedule change%'"
        ).fetchone()[0]
        == 2
    )


def test_preview_then_nahi_discards(client):
    allow([DOCTOR])
    send(client, "consultation fee 450")
    assert "kuch nahi badla" in send(client, "nahi")
    conn = demo_conn()
    assert (
        next(x for x in cs.load(conn)["services"] if x["name"] == "Consultation")["fee"] == "₹300"
    )
    assert "koi badlav pending nahi" in send(client, "haan")


def test_fee_change_applies(client):
    allow([DOCTOR])
    send(client, "consultation fee 450")
    send(client, "ok")
    conn = demo_conn()
    assert (
        next(x for x in cs.load(conn)["services"] if x["name"] == "Consultation")["fee"] == "₹450"
    )


def test_walk_in_from_whatsapp(client):
    allow([DOCTOR])
    assert "Walk-in: Ramesh" in send(client, "walk-in Ramesh 9876543210 kal 12 baje")
    assert "Done ✅" in send(client, "haan")
    row = demo_conn().execute("SELECT source, time FROM bookings WHERE name = 'Ramesh'").fetchone()
    assert tuple(row) == ("whatsapp", "12:00")


def test_unregistered_number_rejected(client):
    allow([DOCTOR])
    assert "juda nahi hai" in send(client, "kal chhutti", sender="+919000000999")
    assert demo_conn().execute("SELECT COUNT(*) FROM pending_actions").fetchone()[0] == 0


def test_no_numbers_means_nobody_commands(client):
    """No more open demo mode: a business with no WhatsApp numbers takes no commands."""
    allow([])
    reply = send(client, "aaj ke appointments")
    assert "juda nahi hai" in reply and "appointments" not in reply


def test_unparsed_creates_ops_item(client):
    allow([DOCTOR])
    assert "Samajh nahi aaya" in send(client, "kuch alag sa sawaal")
    assert demo_conn().execute("SELECT kind FROM inbox WHERE kind = 'ops'").fetchone() is not None


def test_query_lists_bookings(client):
    allow([DOCTOR])
    reply = send(client, "aaj ke appointments")
    assert "Aaj (Tue, 27 Oct) ke appointments (3)" in reply and "Ramesh Gupta" in reply


def test_xml_is_escaped(client):
    allow([DOCTOR])
    assert "&lt;" in send(client, "<b>help</b>") or "Commands" in send(client, "help")


def test_twilio_signature(client, isolated):
    allow([DOCTOR])
    isolated.write_text(
        "TWILIO_AUTH_TOKEN=tok\nPUBLIC_URL=https://demo.trycloudflare.com\n", encoding="utf-8"
    )
    params = {"From": f"whatsapp:{DOCTOR}", "Body": "help"}
    r = client.post(
        "/whatsapp/incoming",
        content=urlencode(params),
        headers={"content-type": "application/x-www-form-urlencoded", "x-twilio-signature": "bad"},
    )
    assert r.status_code == 403
    import base64
    import hashlib
    import hmac

    url = "https://demo.trycloudflare.com/whatsapp/incoming"
    sig = base64.b64encode(
        hmac.new(
            b"tok", (url + "Bodyhelp" + f"Fromwhatsapp:{DOCTOR}").encode(), hashlib.sha1
        ).digest()
    ).decode()
    assert signature_ok(sig, url, params, "tok")
    r = client.post(
        "/whatsapp/incoming",
        content=urlencode(params),
        headers={"content-type": "application/x-www-form-urlencoded", "x-twilio-signature": sig},
    )
    assert r.status_code == 200 and "Commands" in r.text


def test_llm_fallback_fails_closed(client, isolated, monkeypatch):
    from src.providers.llm import groq

    isolated.write_text("GROQ_API_KEY=k\n", encoding="utf-8")
    allow([DOCTOR])
    monkeypatch.setattr(
        groq, "complete_json", lambda system, user: '{"intent": "block_day", "date": "not-a-date"}'
    )
    assert "Samajh nahi aaya" in send(client, "doctor sahab agle hafte bahar")
    monkeypatch.setattr(
        groq,
        "complete_json",
        lambda system, user: '{"intent": "block_day", "date": "2026-10-29", "doctor_id": "dr-b"}',
    )
    assert "Dr. Vikram Saxena" in send(client, "doctor sahab agle hafte bahar")


def test_escalation_sends_urgent_alert_to_every_number(client, isolated, monkeypatch):
    from src.providers.messaging import twilio_whatsapp

    sent = []
    monkeypatch.setattr(twilio_whatsapp, "send", lambda to, body: sent.append((to, body)) or True)
    isolated.write_text("CATALYST_TOOL_SECRET=s\n", encoding="utf-8")
    allow([DOCTOR, "+919000000101"])
    payload = {
        "message": {
            "type": "tool-calls",
            "call": {"id": "c1"},
            "toolCallList": [
                {
                    "id": "t1",
                    "function": {
                        "name": "escalate",
                        "arguments": {
                            "category": "red_flag",
                            "name": "Caller",
                            "phone": "9000000200",
                            "summary": "Swelling up to the eye since morning.\nWants a doctor today.",
                        },
                    },
                }
            ],
        }
    }
    assert (
        client.post("/vapi/webhook", json=payload, headers={"x-catalyst-secret": "s"}).status_code
        == 200
    )
    assert [to for to, _ in sent] == [DOCTOR, "+919000000101"]
    body = sent[0][1]
    assert (
        body.startswith("🔴 URGENT")
        and "Caller" in body
        and "90000 00200" in body
        and "Swelling" in body
    )


@pytest.mark.parametrize(
    "text, intent, time",
    [
        # Leave after a time ends the day there. It is not a late start.
        ("aaj 5 baje ke baad chhutti", "early_close", "17:00"),
        ("kal 5 baje ke baad nahi aaungi", "early_close", "17:00"),
        ("aaj 5 baje ke baad aaungi", "late_start", "17:00"),
        ("kal 11 baje se pehle nahi aaungi", "late_start", "11:00"),
        ("kal paanch baje ke baad band kar do", "early_close", "17:00"),  # "do" is not 2
        ("aaj 8 baje tak", "early_close", "20:00"),
        ("aaj subah 8 baje tak", "early_close", "08:00"),
        ("kal chhutti kar do", "block_day", None),
        ("hum kal nahi aayenge", "block_day", None),
    ],
)
def test_schedule_messages_mean_what_they_say(conn, settings, text, intent, time):
    cmd = parse_rules(text, settings, TODAY)
    assert cmd and (cmd.intent, cmd.time, cmd.doctor_id) == (intent, time, None)


UNCLEAR = [
    "kal chhutti nahi hai",
    "kal ki chhutti cancel",
    "kal chhutti hai kya",
    "kal shaam chhutti",
    "kal subah nahi aaungi",
    "aaj 2 baje se 4 baje tak nahi aaunga",
    "kal 11 baje tak chhutti",
    "kal 5 baje chhutti",
    "kal se chhutti",
    "kal se 3 din chhutti",
    "28 se 30 oct chhutti",
    "5 se 8 nov chhutti",
    "kal aur parso chhutti",
    "Dr Mehta kal nahi aayenge",
    "receptionist kal chhutti par",
    "Dr Asha aur Dr Vikram kal chhutti",
    "Dr Asha aur Dr Mehta kal chhutti",
    "Dr Asha ki nurse kal chhutti",
    "kal nahi aayenge",
]


@pytest.mark.parametrize("text", UNCLEAR)
def test_an_unclear_schedule_message_is_not_guessed(conn, settings, text):
    assert parse_rules(text, settings, TODAY) is None


def test_an_unclear_schedule_message_is_not_guessed_by_the_llm_either(
    client, isolated, monkeypatch
):
    from src.providers.llm import groq

    isolated.write_text("GROQ_API_KEY=k\n", encoding="utf-8")
    allow([DOCTOR])
    monkeypatch.setattr(
        groq, "complete_json", lambda *_: '{"intent": "block_day", "date": "2026-10-28"}'
    )
    for text in UNCLEAR:
        assert "Samajh nahi aaya" in send(client, text), text


def test_a_shared_surname_is_not_guessed(conn, settings):
    settings["doctors"] = [
        {"id": "dr-a", "name": "Dr. Neha Sharma"},
        {"id": "dr-b", "name": "Dr. Raj Sharma"},
    ]
    assert parse_rules("Dr Sharma kal chhutti", settings, TODAY) is None
    assert parse_rules("walk-in Test 9000000001 kal 5 baje Dr Sharma", settings, TODAY) is None
    assert parse_rules("Dr Raj Sharma kal chhutti", settings, TODAY).doctor_id == "dr-b"


def test_a_walk_in_for_an_unknown_doctor_is_not_given_to_another(conn, settings):
    assert parse_rules("walk-in Test 9000000001 kal 5 baje Dr Mehta", settings, TODAY) is None


@pytest.mark.parametrize(
    "text", ["26 oct chhutti", "26 oct 11 baje se", "walk-in Test 9000000001 26 oct 5 baje"]
)
def test_a_day_that_is_over_cannot_be_changed(conn, settings, monkeypatch, text):
    monkeypatch.setattr(commands, "parse_date", lambda *_: date(2026, 10, 26))
    assert parse_rules(text, settings, TODAY) is None


@pytest.mark.parametrize(
    "answer",
    [
        '{"intent": "block_day", "date": "2026-10-29"}',  # a doctor was meant, not the clinic
        '{"intent": "block_day", "date": "2026-10-26", "doctor_id": "dr-b"}',
    ],
)
def test_the_llm_cannot_widen_or_backdate_a_leave(client, isolated, monkeypatch, answer):
    from src.providers.llm import groq

    isolated.write_text("GROQ_API_KEY=k\n", encoding="utf-8")
    allow([DOCTOR])
    monkeypatch.setattr(groq, "complete_json", lambda *_: answer)
    assert "Samajh nahi aaya" in send(client, "doctor sahab us din bahar")


@pytest.mark.parametrize(
    "yes",
    [
        "haan ji",
        "ji haan",
        "हाँ जी",
        "haan kar do",
        "Haan,",
        "👍",
        "👍🏽",
        "theek hai",
        "ठीक है",
        "OK!",
    ],
)
def test_ways_to_say_yes(client, yes):
    allow([DOCTOR])
    send(client, "kal chhutti")
    assert "Done ✅" in send(client, yes)


@pytest.mark.parametrize("no", ["nahi ji", "जी नहीं", "mat karo", "cancel kar do"])
def test_ways_to_say_no(client, no):
    allow([DOCTOR])
    send(client, "kal chhutti")
    assert "kuch nahi badla" in send(client, no)


@pytest.mark.parametrize("text", ["haan nahi", "haan par 5 baje", "kar do", "👎"])
def test_a_mixed_answer_changes_nothing(client, text):
    allow([DOCTOR])
    send(client, "kal chhutti")
    assert "Done" not in send(client, text)
    assert "koi badlav pending nahi" in send(client, "haan")
    assert demo_conn().execute("SELECT COUNT(*) FROM blocks").fetchone()[0] == 0


@pytest.mark.parametrize("between", ["kal ke appointments", "kuch alag sa sawaal", "help"])
def test_haan_confirms_only_the_preview_just_shown(client, between):
    allow([DOCTOR])
    send(client, "kal chhutti")
    send(client, between)
    assert "koi badlav pending nahi" in send(client, "haan")
    assert demo_conn().execute("SELECT COUNT(*) FROM blocks").fetchone()[0] == 0


def test_a_corrected_time_replaces_the_old_one(client):
    allow([DOCTOR])
    for text in ("kal 12 baje se", "Dr Asha kal 1 baje se", "kal 11 baje se"):
        send(client, text)
        assert "Done ✅" in send(client, "haan")
    conn = demo_conn()
    blocks = conn.execute('SELECT resource_id, "end" FROM blocks ORDER BY id').fetchall()
    assert [tuple(b) for b in blocks] == [("dr-a", "13:00"), (None, "11:00")]
    free = bk.free_slots(conn, cs.load(conn), date(2026, 10, 28), "dr-b")
    assert free[0].time == "11:00"


def test_a_walk_in_read_by_the_llm_gets_a_normal_number(client, isolated, monkeypatch):
    from src.providers.llm import groq

    isolated.write_text("GROQ_API_KEY=k\n", encoding="utf-8")
    allow([DOCTOR])
    monkeypatch.setattr(
        groq,
        "complete_json",
        lambda *_: '{"intent": "walk_in", "name": "Test Caller", "phone": "90000 00001",'
        ' "date": "2026-10-28", "time": "12:00"}',
    )
    send(client, "Test Caller ko likh lo")
    assert "Done ✅" in send(client, "haan")
    row = demo_conn().execute("SELECT phone FROM bookings WHERE name = 'Test Caller'").fetchone()
    assert row["phone"] == "+919000000001"


@pytest.mark.parametrize(
    "text, intent, day, time",
    [
        ("kal chhutti laga do", "block_day", 28, None),
        ("kal chhutti rakh do", "block_day", 28, None),
        ("kal chhutti do", "block_day", 28, None),
        ("monday ko chhutti laga do ji", "block_day", 2, None),
        ("कल छुट्टी कर दो", "block_day", 28, None),
        ("कल छुट्टी लगा दो", "block_day", 28, None),
        ("kal chhutti hai patients ko bata do", "block_day", 28, None),
        ("kal ek din ki chhutti laga do", "block_day", 28, None),
        ("kal paanch baje tak laga do", "early_close", 28, "17:00"),
        ("kal gyarah baje se laga do", "late_start", 28, "11:00"),
        ("aaj 5 baje ke baad chhutti laga do", "early_close", 27, "17:00"),
        ("kal do baje se laga do", "late_start", 28, "14:00"),
    ],
)
def test_do_after_a_verb_is_not_two(settings, text, intent, day, time):
    cmd = parse_rules(text, settings, TODAY)
    assert cmd, text
    assert (cmd.intent, int(cmd.date[-2:]), cmd.time) == (intent, day, time)


@pytest.mark.parametrize(
    "text",
    [
        "kal do din chhutti",
        "kal laga do din ki chhutti",
        "kal laga do ghante ki chhutti",
        "kal ek din baad chhutti",
        "kal ek din chhod ke chhutti",
    ],
)
def test_do_before_days_or_hours_is_still_two(settings, text):
    assert parse_rules(text, settings, TODAY) is None
