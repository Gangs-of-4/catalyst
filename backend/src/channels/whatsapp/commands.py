"""Owner commands on WhatsApp (C8): parse -> preview -> "Haan" -> apply. Rule-based, with an optional LLM fallback.

Every write is previewed and stored as a pending action per sender (ADR-0034). Reads answer at once.
Which commands a business has comes from its template: the module picks the parser (bookings here,
orders in order_commands.py) and `vertical.yaml` `whatsapp.commands` lists what is enabled.
"""

import json
import re
from datetime import date, datetime, timedelta

from pydantic import BaseModel, ValidationError, field_validator

from ... import inbox
from ...agents import instructions
from ...booking import service as bk
from ...booking.when import (
    NUMBER_WORDS,
    parse_date,
    parse_part_of_day,
    parse_time,
    short_date,
    spoken_time,
)
from ...core import config, db, tenancy
from ...core import phone as ph
from ...core import settings as cs
from ...providers.llm import groq
from ...verticals import loader
from . import order_commands, summary

READ_INTENTS = ("help", "query_day", "callbacks", "summary")
WRITE_INTENTS = ("block_day", "late_start", "early_close", "set_fee", "walk_in", "add_instruction")
ALL_INTENTS = READ_INTENTS + WRITE_INTENTS + order_commands.READS + order_commands.WRITES
ORDER_STATUSES = ("new", "confirmed", "dispatched", "delivered", "cancelled")


class Command(BaseModel):
    """One parsed command. The same schema validates rule and LLM output."""

    intent: str
    date: str | None = None
    doctor_id: str | None = None
    time: str | None = None
    service: str | None = None
    fee: int | None = None
    name: str | None = None
    phone: str | None = None
    product_id: int | None = None
    rate_paise: int | None = None
    order_id: int | None = None
    status: str | None = None
    instruction: str | None = None  # add_instruction: only the new lines, already screened
    rejected: list[dict] = []

    @field_validator("intent")
    @classmethod
    def _intent(cls, v: str) -> str:
        if v not in ALL_INTENTS:
            raise ValueError("unknown intent")
        return v

    @field_validator("status")
    @classmethod
    def _status(cls, v):
        if v is not None and v not in ORDER_STATUSES:
            raise ValueError("unknown order status")
        return v

    @field_validator("date")
    @classmethod
    def _date(cls, v):
        if v is not None:
            date.fromisoformat(v)
        return v

    @field_validator("time")
    @classmethod
    def _time(cls, v):
        if v is not None and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
            raise ValueError("time must be HH:MM")
        return v


def _words(t: str, *options: str) -> bool:
    return any(re.search(r"(?<![\wऀ-ॿ])" + re.escape(o) + r"(?![\wऀ-ॿ])", t) for o in options)


NOT_COMING = (
    "nahi aayenge",
    "nahi aayengi",
    "nahi aaungi",
    "nahi aaunga",
    "nahi aayega",
    "nahi aayegi",
    "nahin aayengi",
    "nahin aayenge",
    "not coming",
    "won't come",
    "nahi aa paungi",
    "nahi aa paunga",
)
LEAVE = (
    "chhutti",
    "chutti",
    "chuti",
    "chhuti",
    "leave",
    "holiday",
    "off",
    "band",
    "absent",
    "छुट्टी",
    "बंद",
    *NOT_COMING,
)
FROM = ("se", "from", "after", "baad", "से", "बाद")
TILL = ("tak", "till", "until", "upto", "तक")
BEFORE = ("pehle", "before", "पहले")
# Words a schedule command can't hold: a "no" or an undo ("kal chhutti nahi hai"), a question, weeks.
UNCLEAR = (
    *("nahi", "nahin", "no", "not", "mat", "नहीं", "मत"),
    *("cancel", "cancelled", "hata", "hatao", "hatana", "remove", "delete", "radd", "रद्द"),
    *("receptionist", "staff", "nurse"),
    *("kya", "क्या", "hafte", "hafta", "week", "mahine", "month", "हफ्ते"),
)
THEY = ("nahi aayega", "nahi aayegi", "nahi aayenge", "nahi aayengi")
THEY += ("nahin aayenge", "nahin aayengi", "not coming", "absent")
US = ("hum", "ham", "clinic")
QUERY = ("appointments", "appointment", "schedule", "bookings", "booking", "patients", "list")
CONFIRM = {"haan", "ha", "haa", "han", "yes", "y", "ok", "okay", "theek", "sahi", "confirm"}
CONFIRM |= {"हाँ", "हां", "ठीक", "सही"}
REJECT = {"nahi", "nahin", "na", "no", "n", "mat", "cancel", "नहीं"}
FILLER = {"ji", "hai", "kar", "do", "karo", "please", "जी", "है", "कर", "दो", "करो"}


def _answer(text: str) -> str:
    """ "yes" or "no" when that is all the message says ("haan ji, kar do", "👍"), else ""."""
    said = set(re.findall(r"[\wऀ-ॿ']+", text.lower().replace("👍", " haan ")))
    for answer, words in (("yes", CONFIRM), ("no", REJECT)):
        if said & words and said <= words | FILLER:
            return answer
    return ""


PHONE = re.compile(r"(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}")


def _doctors_in(s: dict, t: str) -> list[dict]:
    """The doctor named in the text: 'Dr Asha', 'Asha ji', 'Verma madam', 'Doctor B'. More than one
    when two are named, or a surname two of them share."""
    said = []
    for d in s["doctors"]:
        parts = d["name"].lower().replace("dr.", "").split()
        said.append((d, {p for p in parts if len(p) > 2 and _words(t, p)}))
    every = set().union(*(parts for _, parts in said))
    if every:
        whole = [d for d, parts in said if parts == every]  # "Neha Sharma", not every Sharma
        return whole if len(whole) == 1 else [d for d, parts in said if parts]
    m = re.search(r"\b(?:dr\.?|doctor)\s+([a-z]+)", t)
    doc = cs.match_doctor(s, m[0]) if m else None
    return [doc] if doc else []


def _which_doctor(s: dict, t: str) -> tuple[bool, str | None]:
    """(clear, doctor id). Not clear when a doctor is meant but fits nobody here, or more than one:
    that must not become the whole clinic. (True, None) when no doctor is mentioned."""
    found = _doctors_in(s, t)
    titles = len(re.findall(r"(?<![\wऀ-ॿ])(?:dr|doctor|डॉ|डॉक्टर)(?![\wऀ-ॿ])", t))
    if len(found) == 1 and titles <= 1:
        return True, found[0]["id"]
    return not found and not titles, None


def parse_rules(text: str, s: dict, today: date) -> Command | None:
    t = " ".join(text.lower().split())
    if _words(t, "help", "madad", "commands", "menu") or t in ("?", "hi", "hello", "namaste"):
        return Command(intent="help")
    if _words(t, "summary", "report", "hisaab", "hisab"):
        return Command(intent="summary")
    if _words(t, "callback", "callbacks", "call back", "pending"):
        return Command(intent="callbacks")

    phone_m = PHONE.search(t)
    if re.search(r"walk[\s-]?in", t):
        if not phone_m:
            return None
        before = t[re.search(r"walk[\s-]?in", t).end() : phone_m.start()]
        name = " ".join(
            w.capitalize()
            for w in re.findall(r"[a-zऀ-ॿ]+", before)
            if w not in ("ka", "ki", "ke", "naam", "name")
        )
        rest = t[phone_m.end() :]
        d = parse_date(rest, today) or today
        tm = parse_time(re.sub(r"\b(?:dr\.?|doctor)\s+[a-z]+", " ", rest))
        clear, doctor_id = _which_doctor(s, rest)
        if not name or not tm or not clear or d < today:
            return None
        return Command(
            intent="walk_in",
            name=name,
            phone=ph.normalize(phone_m[0]),
            date=d.isoformat(),
            time=tm,
            doctor_id=doctor_id,
        )

    fee_m = re.search(
        r"(.*?)\b(?:fee|fees|fees?\s+ab|charge)\b\s*(?:ab|ko|=|:|kar\s+do|is)?\s*(?:₹|rs\.?|rupees?)?\s*(\d{2,6})(.*)",
        re.sub(r"(?<=\d),(?=\d)", "", t),  # "1,500"
    )
    # "fee 300 se 400 kar do": the second number is the new fee. Two numbers any other way: not clear.
    raised = fee_m and re.match(r"\s*(?:se|to|से)\b[^\d]*?(\d{2,6})\b(?!.*\d)", fee_m[3])
    if fee_m and not raised and re.search(r"\d", fee_m[3]):
        return None
    if fee_m:
        wanted = fee_m[1].strip() or "consultation"
        svc = next(
            (
                x
                for x in s["services"]
                if wanted in x["name"].lower() or x["name"].lower() in wanted
            ),
            None,
        )
        svc = svc or next(
            (
                x
                for x in s["services"]
                if any(w in x["name"].lower() for w in wanted.split() if len(w) > 3)
            ),
            None,
        )
        if not svc:
            return None
        return Command(
            intent="set_fee", service=svc["name"], fee=int((raised or fee_m)[1 if raised else 2])
        )

    if _words(t, *QUERY) and not _words(t, *LEAVE):
        return Command(intent="query_day", date=(parse_date(t, today) or today).isoformat())
    return None if phone_m else _parse_schedule(t, s, today)


_DAY_MONTH = re.compile(
    r"\b\d{1,2}[/-]\d{1,2}\b"
    r"|\b\d{1,2}\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b"
)


_DAY_COUNT = re.compile(
    r"(?:\d|\b(?:"
    + "|".join(w for w in NUMBER_WORDS if w.isascii())
    + r"))\s*(?:din|days?|दिन)(?!\w)"
)
# "laga do", "kar do", "कर दो", "chhutti do": give or do it, not the number 2. But "do baje" is 2.
_DO_VERB = re.compile(
    r"(?<![\w\u0900-\u097f])"
    + r"(kar|kr|kara|karwa|karva|de|laga|lga|rakh|daal|dal|likh|bata|bana|bhej|chhutti|chutti|leave|"
    + r"कर|करा|करवा|दे|लगा|रख|डाल|लिख|बता|बना|भेज|छुट्टी)\s+(?:do|दो)"
    + r"(?![\w\u0900-\u097f])"
    + r"(?!\s*(?:-|(?:baje|bje|बजे|se|से|tak|तक|din|days?|दिन|ghant|घंट|hours?|haft|हफ्त|week|mahin|महीन)))"
)
# "kal ek din ki chhutti" is just tomorrow. Not "ek din baad" or "ek din chhod ke".
_ONE_DAY = re.compile(
    r"(?<![\w\u0900-\u097f])(?:1|one|ek|एक)\s*(?:din|day|दिन)(?=\s+(?:(?:ki|ka|की)\s+)?"
    r"(?:chhutti|chutti|chuti|chhuti|leave|off|holiday|छुट्टी)(?![\w\u0900-\u097f]))"
)
_CLOCK = re.compile(r"baje|bje|बजे|o'clock|\d\s*[:.]\s*\d|\d\s*[ap]\.?m")


def _parse_schedule(t: str, s: dict, today: date) -> Command | None:
    """Leave, a late start or an early close, for one day. None unless it can mean only one thing:
    a wrong guess here closes the clinic at the wrong time."""
    clear, doctor_id = _which_doctor(s, t)
    if not clear or (not doctor_id and _words(t, *THEY) and not _words(t, *US)):
        return None
    rest = t
    for phrase in NOT_COMING:
        rest = rest.replace(phrase, " ")
    if _words(rest, *UNCLEAR):
        return None
    t = _ONE_DAY.sub(" ", t)
    d = parse_date(t, today)
    days = {parse_date(w, today) for w in t.split()} - {None}
    if len(days) > 1 or len(_DAY_MONTH.findall(t)) > 1 or (d and d < today):
        return None

    t_no_doc = re.sub(r"\b(?:dr\.?|doctor)\s+[a-z]+", " ", t)
    # Strip "28/10" and "28 oct" so the date's number isn't read as the hour.
    no_dates = _DAY_MONTH.sub(" ", t_no_doc)
    no_dates = _DO_VERB.sub(" ", no_dates)
    numbers = re.findall(r"\d+(?:[:.]\d+)?", no_dates)
    numbers += [w for w in no_dates.split() if w in NUMBER_WORDS]
    tm = parse_time(no_dates) if re.search(r"\d|baje|बजे", no_dates) else None
    away, before = _words(t, *LEAVE), _words(t, *BEFORE)
    start, end = _words(t, *FROM), _words(t, *TILL)
    if len(numbers) > 1 or _DAY_COUNT.search(t):  # "2 baje se 4 baje tak", "3 din"
        return None
    if away and (_from_a_day(t, today) or (numbers and not _CLOCK.search(no_dates))):
        return None  # "kal se chhutti", "5 se 8 nov chhutti": several days
    if tm and start != end:
        if before and not _words(t, *NOT_COMING):
            return None
        if end and (away or before):  # "5 baje tak band": closed until 5, or open until 5?
            return None
        # "5 baje ke baad chhutti" ends the day at 5; "5 baje ke baad aaungi" starts it.
        closes = end or (away and not before)
        return Command(
            intent="early_close" if closes else "late_start",
            date=(d or today).isoformat(),
            time=_closing_time(s, tm, t) if closes else tm,
            doctor_id=doctor_id,
        )
    if not away or not d or numbers or end or parse_part_of_day(no_dates):
        return None  # "kal shaam chhutti": only a whole day can be closed
    return Command(intent="block_day", date=d.isoformat(), doctor_id=doctor_id)


def _closing_time(s: dict, tm: str, t: str) -> str:
    """ "8 baje tak" is 8 in the evening when the clinic isn't open yet at 8 in the morning."""
    morning = _words(t, "subah", "morning", "सुबह") or re.search(r"\d\s*am\b", t)
    opens = min((start for start, _ in s["sessions"]), default="00:00")
    if "08:00" <= tm < "12:00" and tm <= opens and not morning:
        return f"{int(tm[:2]) + 12}{tm[2:]}"
    return tm


def _from_a_day(t: str, today: date) -> bool:
    """ "kal se chhutti", "28 oct se": leave with no last day."""
    words = t.split()
    return any(
        (w in ("se", "से") and parse_date(" ".join(words[max(i - 2, 0) : i]), today))
        or (w == "from" and parse_date(" ".join(words[i + 1 : i + 3]), today))
        for i, w in enumerate(words)
    )


def _about_schedule(text: str) -> bool:
    """A leave or timing message. If the rules can't read it, the LLM isn't asked: its answer holds
    one day and one time too, so it could only guess."""
    t = " ".join(text.lower().split())
    timed = re.search(r"\d|baje|बजे", t) and _words(t, *FROM, *TILL, *BEFORE)
    return bool(_words(t, *LEAVE) or timed) and not PHONE.search(t)


def parse_llm(text: str, s: dict, today: date) -> Command | None:
    """Fail closed: anything that isn't a valid known command returns None."""
    if not config.env("GROQ_API_KEY"):
        return None
    template = (
        (config.VERTICAL_DIR / "whatsapp-parse-prompt.md")
        .read_text(encoding="utf-8")
        .split("\n---\n", 1)[-1]
    )
    system = (
        template.replace("{today}", f"{today.isoformat()} ({today:%A})")
        .replace("{doctors}", ", ".join(f"{d['id']}: {d['name']}" for d in s["doctors"]))
        .replace("{services}", ", ".join(x["name"] for x in s["services"]))
    )
    raw = groq.complete_json(system, text)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("intent") in (None, "unknown"):
            return None
        cmd = Command.model_validate(data)
    except (json.JSONDecodeError, ValidationError):
        return None
    if cmd.doctor_id and not cs.doctor(s, cmd.doctor_id):
        return None
    if (
        cmd.intent in ("block_day", "late_start", "early_close", "walk_in", "query_day")
        and not cmd.date
    ):
        return None
    if cmd.intent in ("block_day", "late_start", "early_close", "walk_in"):
        clear, doctor_id = _which_doctor(s, " ".join(text.lower().split()))
        if date.fromisoformat(cmd.date) < today or (doctor_id and cmd.doctor_id != doctor_id):
            return None
        if not clear and not cmd.doctor_id:  # "doctor sahab": the LLM may know who, or say nobody
            return None
    if cmd.intent in ("late_start", "early_close", "walk_in") and not cmd.time:
        return None
    if cmd.intent == "set_fee" and (
        not cmd.fee or not any(x["name"] == cmd.service for x in s["services"])
    ):
        return None
    if cmd.intent == "walk_in":
        cmd.phone = ph.normalize(cmd.phone)
        if not (cmd.name and cmd.phone):
            return None
    return cmd


# ---------- wording ----------


def day_word(d: date, today: date) -> str:
    rel = {0: "aaj", 1: "kal", 2: "parso"}.get((d - today).days)
    return f"{rel} ({short_date(d)})" if rel else short_date(d)


def who(s: dict, doctor_id: str | None) -> str:
    return cs.doctor_name(s, doctor_id) if doctor_id else "Poori clinic"


HELP = (
    "Commands:\n"
    "• aaj / kal ke appointments\n"
    "• callbacks\n"
    "• summary\n"
    "• kal chhutti  |  Dr Asha kal nahi aayengi\n"
    "• aaj 11 baje se  |  aaj 6 baje tak\n"
    "• consultation fee 400\n"
    "• walk-in Ramesh 9876543210 aaj 5 baje\n"
    "Har badlav pehle preview hoga; 'Haan' bhejne par hi lagega."
)


def preview(conn: db.Conn, s: dict, cmd: Command, today: date) -> str | None:
    """The preview text for a write, or None if it can't be applied (with the reason in an error string)."""
    if cmd.intent == "set_fee":
        old = next(x["fee"] for x in s["services"] if x["name"] == cmd.service)
        return f"{cmd.service} fee: {old} → ₹{cmd.fee}. Sahi hai? Haan/Nahi"
    d = date.fromisoformat(cmd.date)
    if d < today:
        return None
    if cmd.intent == "walk_in":
        doc = cs.doctor(s, cmd.doctor_id) if cmd.doctor_id else _free_doctor(conn, s, d, cmd.time)
        name = doc["name"] if doc else "koi bhi free doctor"
        return f"Walk-in: {cmd.name}, {ph.spoken(cmd.phone)} — {day_word(d, today)}, {spoken_time(cmd.time)}, {name}. Sahi hai? Haan/Nahi"
    start, end = _block_range(cmd)
    affected = bk.affected_bookings(conn, s, d, cmd.doctor_id, start, end)
    if cmd.intent == "block_day":
        line = f"{who(s, cmd.doctor_id)} — {day_word(d, today)} chhutti. Us din ke slots band."
    elif cmd.intent == "late_start":
        line = f"{who(s, cmd.doctor_id)} — {day_word(d, today)} {spoken_time(cmd.time)} se available. Usse pehle ke slots band."
    else:
        line = f"{who(s, cmd.doctor_id)} — {day_word(d, today)} {spoken_time(cmd.time)} tak available. Uske baad ke slots band."
    if affected:
        line += f"\n{len(affected)} booked patient(s) is time mein hain — unhe callback list mein daal dungi taaki staff time badal sake."
    return line + "\nSahi hai? Haan/Nahi"


def _block_range(cmd: Command) -> tuple[str | None, str | None]:
    if cmd.intent == "late_start":
        return "00:00", cmd.time
    if cmd.intent == "early_close":
        return cmd.time, "23:59"
    return None, None


def _free_doctor(conn: db.Conn, s: dict, d: date, time: str) -> dict | None:
    free = [sl for sl in bk.free_slots(conn, s, d) if sl.time == time]
    return cs.doctor(s, free[0].resource_id) if free else None


def apply(conn: db.Conn, s: dict, cmd: Command) -> str:
    """Apply a confirmed write. Returns the reply text."""
    if cmd.intent == "set_fee":
        for x in s["services"]:
            if x["name"] == cmd.service:
                x["fee"] = f"₹{cmd.fee}"
        cs.save(conn, s)
        return f"Done ✅ {cmd.service} fee ab ₹{cmd.fee}. Agent ko bhi bata diya hai."
    d = date.fromisoformat(cmd.date)
    if cmd.intent == "walk_in":
        doc = cs.doctor(s, cmd.doctor_id) if cmd.doctor_id else _free_doctor(conn, s, d, cmd.time)
        if not doc:
            return "Yeh slot ab free nahi hai. 'kal ke appointments' bhej kar free time dekhein."
        try:
            bk.book(conn, s, doc["id"], d, cmd.time, cmd.name, cmd.phone, "whatsapp")
        except bk.BookingError as e:
            alt = ", ".join(
                f"{spoken_time(a.time)} {cs.doctor_name(s, a.resource_id)}"
                for a in e.alternatives[:3]
            )
            return "Yeh slot free nahi hai." + (f" Free: {alt}." if alt else "")
        return f"Done ✅ {cmd.name} — {short_date(d)}, {spoken_time(cmd.time)}, {doc['name']}. Desk par dikh raha hai."
    start, end = _block_range(cmd)
    affected = bk.affected_bookings(conn, s, d, cmd.doctor_id, start, end)
    kind = {"block_day": "holiday" if not cmd.doctor_id else "leave"}.get(cmd.intent, cmd.intent)
    # "kal 11 baje se" after "kal 12 baje se" is a correction: the new time replaces the old one.
    replaced = [
        b["id"]
        for b in bk.blocks_on(conn, d)
        if b["kind"] == kind
        and b["resource_id"] == cmd.doctor_id
        and kind in ("late_start", "early_close")
    ]
    bk.add_block(conn, d, kind, "whatsapp", cmd.doctor_id, start, end)
    for block_id in replaced:
        bk.remove_block(conn, block_id)
    for b in affected:
        inbox.create(
            conn,
            "callback",
            name=b["name"],
            phone=b["phone"],
            reason="other",
            note=f"Booking {short_date(d)} {spoken_time(b['time'])} affected by schedule change; offer a new time.",
        )
    extra = f" {len(affected)} patient(s) callback list mein." if affected else ""
    return f"Done ✅ Live hai.{extra}"


def answer_read(conn: db.Conn, s: dict, cmd: Command, today: date) -> str:
    if cmd.intent == "help":
        return HELP
    if cmd.intent == "summary":
        return summary.summary_text(s["name"], today, summary.day_stats(conn, today))
    if cmd.intent == "callbacks":
        items = inbox.open_items(conn)
        if not items:
            return "Koi pending callback nahi hai."
        lines = [f"Pending ({len(items)}):"]
        for it in items[:10]:
            mark = "🔴 " if it["urgent"] else "• "
            lines.append(
                f"{mark}{it['name'] or 'No name'} {ph.spoken(it['phone'])} — {(it['note'] or it['reason'] or '')[:80]}"
            )
        return "\n".join(lines)
    d = date.fromisoformat(cmd.date)
    rows = conn.execute(
        "SELECT * FROM bookings WHERE tenant_id = ? AND date = ? AND status != 'cancelled'"
        " ORDER BY time",
        (conn.tid, d.isoformat()),
    ).fetchall()
    word = day_word(d, today)
    head = f"{word[0].upper()}{word[1:]} ke appointments ({len(rows)}):"
    if bk.is_closed(s, d):
        head += " (clinic band)"
    lines = [head]
    for doc in s["doctors"]:
        mine = [r for r in rows if r["resource_id"] == doc["id"]]
        listing = (
            "; ".join(
                f"{spoken_time(r['time'])} {r['name']}"
                + ("" if r["status"] == "booked" else f" ({r['status']})")
                for r in mine
            )
            or "koi nahi"
        )
        lines.append(f"{doc['name']}: {listing}")
    for b in bk.blocks_on(conn, d):
        lines.append(
            f"⛔ {who(s, b['resource_id'])}: {b['kind'].replace('_', ' ')}"
            + (f" {b['start']}–{b['end']}" if b["start"] else "")
        )
    pending = len(inbox.open_items(conn))
    lines.append(f"Pending callbacks: {pending}")
    return "\n".join(lines)


# ---------- conversation state ----------


def save_pending(conn: db.Conn, sender: str, cmd: Command) -> None:
    with conn:
        conn.execute(
            "INSERT INTO pending_actions (tenant_id, sender, action, created_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (tenant_id, sender)"
            " DO UPDATE SET action = excluded.action, created_at = excluded.created_at",
            (conn.tid, sender, cmd.model_dump_json(), db.stamp()),
        )


def take_pending(conn: db.Conn, s: dict, sender: str) -> Command | None:
    row = conn.execute(
        "SELECT * FROM pending_actions WHERE tenant_id = ? AND sender = ?", (conn.tid, sender)
    ).fetchone()
    drop_pending(conn, sender)
    if not row:
        return None
    age = config.now() - datetime.fromisoformat(row["created_at"])
    if age > timedelta(minutes=int(s.get("preview_expiry_min", 30))):
        return None
    return Command.model_validate_json(row["action"])


def drop_pending(conn: db.Conn, sender: str) -> None:
    with conn:
        conn.execute(
            "DELETE FROM pending_actions WHERE tenant_id = ? AND sender = ?", (conn.tid, sender)
        )


def has_pending(conn: db.Conn, sender: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM pending_actions WHERE tenant_id = ? AND sender = ?", (conn.tid, sender)
        ).fetchone()
        is not None
    )


INSTRUCTION = re.compile(r"^(?:agent|assistant)\s+(?:ko\s+)?(?:bolo|batao|bata do|bol do)\b", re.I)
NOT_ENABLED = "Yeh command is business ke liye nahi hai. 'help' bhejein."


def _rejected_lines(rejected: list[dict]) -> str:
    return "\n".join(f"• {r['line']} — {r['reason']}" for r in rejected)


def _preview_instruction(conn: db.Conn, sender: str, cmd: Command) -> str:
    """Screen the new lines now; preview only if something can be added (contracts.md §4)."""
    try:
        screened = instructions.add(conn, cmd.instruction or "")
    except instructions.TooLong as e:
        return str(e)
    if not screened.accepted:
        head = "Yeh agent ko nahi bata sakte, kuch nahi badla:\n"
        return head + _rejected_lines(screened.rejected)
    save_pending(
        conn,
        sender,
        Command(intent="add_instruction", instruction=screened.text, rejected=screened.rejected),
    )
    lines = ["Agent ko yeh bhi bataya jayega:"] + [f"• {x}" for x in screened.accepted]
    if screened.rejected:
        lines += ["Yeh nahi jodenge:", _rejected_lines(screened.rejected)]
    return "\n".join([*lines, "Sahi hai? Haan/Nahi"])


def _parse(conn: db.Conn, s: dict, text: str, today: date, selling: bool) -> Command | str | None:
    """The module's parser: orders (wholesale) or bookings (clinic). A str is a reply asking again."""
    t = " ".join(text.lower().strip(" .!?।").split())
    said = " ".join(text.strip().split())
    m = INSTRUCTION.match(said)
    if m:
        rest = said[m.end() :].strip(" :,-")
        if not rest:
            return "'agent ko bolo' ke baad likhiye agent ko kya batana hai."
        return Command(intent="add_instruction", instruction=rest)
    if selling:
        if _words(t, "help", "madad", "commands", "menu") or t in ("?", "hi", "hello", "namaste"):
            return Command(intent="help")
        if _words(t, "summary", "report", "hisaab", "hisab"):
            return Command(intent="summary")
        if _words(t, "callback", "callbacks", "call back", "pending"):
            return Command(intent="callbacks")
        return order_commands.parse(conn, text, Command)
    cmd = parse_rules(text, s, today)
    return cmd if cmd or _about_schedule(text) else parse_llm(text, s, today)


def handle(conn: db.Conn, sender: str, text: str) -> tuple[str, bool]:
    """Reply to one message from one of the business's own numbers. Returns (reply, agent_changed):
    agent_changed means the voice agent's facts changed and it must be re-synced."""
    s = cs.load(conn)
    today = config.now().date()
    template = tenancy.get(conn, conn.tid)["template"]
    selling = "orders" in loader.modules(template)
    enabled = loader.whatsapp_commands(template) | {"help"}
    answer = _answer(text)
    if answer and has_pending(conn, sender):
        cmd = take_pending(conn, s, sender)
        if cmd is None:
            return "Woh preview purana ho gaya. Command dobara bhejein.", False
        if answer == "no":
            return "Theek hai, kuch nahi badla.", False
        if cmd.intent not in enabled:  # switched off since the preview
            return NOT_ENABLED, False
        if cmd.intent in order_commands.WRITES:
            return order_commands.apply(conn, cmd), False  # rates and stock aren't in the prompt
        if cmd.intent == "add_instruction":
            try:
                instructions.append(conn, cmd.instruction or "", cmd.rejected, "whatsapp")
            except instructions.TooLong as e:
                return str(e), False
            return "Ho gaya — agent ab yeh maanega.", True
        return apply(conn, s, cmd), cmd.intent != "walk_in"
    if answer:
        return "Abhi koi badlav pending nahi hai. 'help' bhejein.", False

    # "Haan" answers only the preview just shown, never an older one.
    drop_pending(conn, sender)
    cmd = _parse(conn, s, text, today, selling)
    if isinstance(cmd, str):
        return cmd, False
    if cmd is not None and cmd.intent not in enabled:
        return NOT_ENABLED, False
    if cmd is None:
        # The message text goes to the inbox (DB) so our team can act on it the same day; never to logs.
        inbox.create(
            conn, "ops", phone=sender, reason="whatsapp_unparsed", note=f"WhatsApp: {text[:300]}"
        )
        return "Samajh nahi aaya — team dekh legi.", False
    if cmd.intent == "add_instruction":
        return _preview_instruction(conn, sender, cmd), False
    if selling and cmd.intent == "help":
        return order_commands.HELP, False
    if selling and cmd.intent == "summary":
        return order_commands.summary(conn, s["name"]), False
    if cmd.intent == "orders_today":
        return order_commands.orders_today(conn), False
    if cmd.intent in READ_INTENTS:
        return answer_read(conn, s, cmd, today), False
    if cmd.intent in order_commands.WRITES:
        text_preview, needs_confirm = order_commands.preview(conn, cmd)
        if needs_confirm:
            save_pending(conn, sender, cmd)
        return text_preview, False
    text_preview = preview(conn, s, cmd, today)
    if text_preview is None:
        return "Yeh date nikal chuki hai. Aaj ya aage ki date bhejein.", False
    save_pending(conn, sender, cmd)
    return text_preview, False
