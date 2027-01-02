"""Slots, bookings and blocks for one business. The DB index is the double-booking lock (C4).

Every function takes a connection scoped to one business (`conn.tid`)."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .. import analytics
from ..core import config, db
from ..core import settings as cs

STATUSES = ("booked", "arrived", "no_show", "done", "cancelled")
ACTIVE = ("booked", "arrived", "done")  # occupy the slot; cancelled and no_show free it
SOURCES = ("phone", "whatsapp", "walk_in")
SEARCH_DAYS = 7
LATE_GRACE_MIN = 60  # a caller running this late can still move or cancel today's appointment


class BookingError(Exception):
    def __init__(self, code: str, message: str, alternatives: list | None = None):
        super().__init__(message)
        self.code = code
        self.alternatives = alternatives or []


@dataclass(frozen=True)
class Slot:
    resource_id: str
    date: date
    time: str  # HH:MM


def _minutes(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def session_times(s: dict) -> list[str]:
    """Every slot start in the clinic's sessions."""
    step = int(s["slot_min"])
    out = []
    for start, end in s["sessions"]:
        t = _minutes(start)
        while t + step <= _minutes(end):
            out.append(_hhmm(t))
            t += step
    return sorted(set(out))


def _length(s: dict, booking) -> int:
    """A booking's minutes: the slot length when it was made. Settings keep each earlier length with
    the moment it was changed (`slot_changes`)."""
    for changed_at, old in s.get("slot_changes", []):
        if booking["created_at"] <= changed_at:
            return int(old)
    return int(s["slot_min"])


def _overlaps(s: dict, bookings, resource_id: str, time: str) -> bool:
    """Whether an active booking of this doctor covers any part of the slot at `time`. Equal starts
    aren't enough once the slot length has changed."""
    t0 = _minutes(time)
    t1 = t0 + int(s["slot_min"])
    return any(
        b["resource_id"] == resource_id
        and _minutes(b["time"]) < t1
        and t0 < _minutes(b["time"]) + _length(s, b)
        for b in bookings
    )


def is_closed(s: dict, d: date) -> bool:
    return d.weekday() in s.get("closed_weekdays", [])


def blocks_on(conn: db.Conn, d: date) -> list[db.Row]:
    return conn.execute(
        "SELECT * FROM blocks WHERE tenant_id = ? AND date = ?", (conn.tid, d.isoformat())
    ).fetchall()


def _blocking(blocks: list, resource_id: str, time: str, step: int) -> db.Row | None:
    t0, t1 = _minutes(time), _minutes(time) + step
    for b in blocks:
        if b["resource_id"] not in (None, resource_id):
            continue
        if b["start"] is None or (_minutes(b["start"]) < t1 and t0 < _minutes(b["end"])):
            return b
    return None


def day_grid(conn: db.Conn, s: dict, d: date) -> dict:
    """Per doctor, every slot of the day with its state: free, booked, blocked or past."""
    step = int(s["slot_min"])
    now = config.now()
    blocks = blocks_on(conn, d)
    rows = conn.execute(
        "SELECT * FROM bookings WHERE tenant_id = ? AND date = ? AND status NOT IN ('cancelled')"
        " ORDER BY time, id",
        (conn.tid, d.isoformat()),
    ).fetchall()
    closed = is_closed(s, d)
    active_rows = [r for r in rows if r["status"] in ACTIVE]
    columns = []
    for doc in s["doctors"]:
        slots = []
        for t in session_times(s):
            bookings = [dict(r) for r in rows if r["resource_id"] == doc["id"] and r["time"] == t]
            block = _blocking(blocks, doc["id"], t, step)
            past = d < now.date() or (d == now.date() and _minutes(t) <= now.hour * 60 + now.minute)
            active = [b for b in bookings if b["status"] in ACTIVE]
            if active:
                state = "booked"
            elif closed or block:
                state = "blocked"
            elif past:
                state = "past"
            elif _overlaps(s, active_rows, doc["id"], t):  # a booking made with another slot length
                state = "blocked"
            else:
                state = "free"
            slots.append(
                {
                    "time": t,
                    "state": state,
                    "past": past,
                    "bookings": bookings,
                    "block": (block["kind"] if block else ("closed" if closed else None)),
                }
            )
        columns.append({"doctor": doc, "slots": slots})
    # bookings outside the grid (after a slot-length change, or of a removed doctor) still show
    grid_times, current = set(session_times(s)), {doc["id"] for doc in s["doctors"]}
    stray = [
        dict(r) for r in rows if r["time"] not in grid_times or r["resource_id"] not in current
    ]
    return {"date": d.isoformat(), "closed": closed, "columns": columns, "stray": stray}


def free_slots(conn: db.Conn, s: dict, d: date, resource_id: str | None = None) -> list[Slot]:
    if is_closed(s, d):
        return []
    step = int(s["slot_min"])
    now = config.now()
    if d < now.date():
        return []
    blocks = blocks_on(conn, d)
    active = conn.execute(
        "SELECT resource_id, time, created_at FROM bookings WHERE tenant_id = ? AND date = ?"
        f" AND status IN {ACTIVE}",
        (conn.tid, d.isoformat()),
    ).fetchall()
    doctors = [doc["id"] for doc in s["doctors"] if resource_id in (None, doc["id"])]
    out = []
    for t in session_times(s):
        if d == now.date() and _minutes(t) <= now.hour * 60 + now.minute:
            continue
        for rid in doctors:
            if not _overlaps(s, active, rid, t) and not _blocking(blocks, rid, t, step):
                out.append(Slot(rid, d, t))
    return out


def find_slots(
    conn: db.Conn,
    s: dict,
    day: date,
    pref_time: str | None = None,
    resource_id: str | None = None,
    limit: int = 3,
    window: tuple[str, str] | None = None,
) -> list[Slot]:
    """The `limit` slots nearest to the preferred time on `day`, or on the next open day within a week.

    `window` (from, until) is a part of the day instead of a time: only slots inside it, or the
    nearest ones to it when that day has none inside."""
    for offset in range(SEARCH_DAYS + 1):
        d = day + timedelta(days=offset)
        slots = free_slots(conn, s, d, resource_id)
        if not slots:
            continue
        # With "any doctor", one slot per time: the first free doctor in settings order.
        by_time: dict[str, Slot] = {}
        for sl in slots:
            by_time.setdefault(sl.time, sl)
        if window:
            first, last = _minutes(window[0]), _minutes(window[1])
            inside = [sl for t, sl in by_time.items() if first <= _minutes(t) < last]
            if inside:
                return sorted(inside, key=lambda sl: sl.time)[:limit]
        else:
            first = last = _minutes(pref_time) if pref_time else 0
        ordered = sorted(
            by_time.values(),
            key=lambda sl: (max(first - _minutes(sl.time), _minutes(sl.time) - last, 0), sl.time),
        )
        return sorted(ordered[:limit], key=lambda sl: sl.time)
    return []


def book(
    conn: db.Conn,
    s: dict,
    resource_id: str,
    d: date,
    time: str,
    name: str,
    phone: str | None,
    source: str,
    reason: str | None = None,
    call_id: str | None = None,
    _commit: bool = True,
    _event: str | None = "booking_created",
) -> int:
    """Insert a booking. Raises BookingError('SLOT_TAKEN', alternatives=…) if the slot is gone."""
    if source not in SOURCES:
        raise BookingError("VALIDATION", f"Unknown source {source}")
    if not cs.doctor(s, resource_id):
        raise BookingError("VALIDATION", "Unknown doctor")
    if not name.strip():
        raise BookingError("VALIDATION", "Name is required")
    valid = {(sl.resource_id, sl.time) for sl in free_slots(conn, s, d, resource_id)}
    if (resource_id, time) not in valid:
        # Either already booked, blocked, closed, past, or not a slot start. Same answer for the caller.
        code = "SLOT_TAKEN" if time in session_times(s) else "VALIDATION"
        raise BookingError(code, "That slot is not available", find_slots(conn, s, d, time, None))
    ts = db.stamp()
    try:
        row = conn.execute(
            "INSERT INTO bookings (tenant_id, resource_id, date, time, status, source, name, phone,"
            " reason, call_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'booked', ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (
                conn.tid,
                resource_id,
                d.isoformat(),
                time,
                source,
                name.strip(),
                phone,
                (reason or "").strip()[:80] or None,
                call_id,
                ts,
                ts,
            ),
        ).fetchone()
        if _event:
            analytics.record(conn, _event, commit=False)
        if _commit:
            conn.commit()
    except db.Conflict as e:
        # Postgres aborts the transaction on a failed insert; roll back before reading alternatives.
        conn.rollback()
        raise BookingError(
            "SLOT_TAKEN", "That slot was just taken", find_slots(conn, s, d, time, None)
        ) from e
    return row["id"]


def get(conn: db.Conn, booking_id: int) -> db.Row | None:
    return conn.execute(
        "SELECT * FROM bookings WHERE tenant_id = ? AND id = ?", (conn.tid, booking_id)
    ).fetchone()


def upcoming_for_phone(conn: db.Conn, phone: str) -> list[db.Row]:
    """Not today's earlier visits: the desk may never have marked them done."""
    since = config.now() - timedelta(minutes=LATE_GRACE_MIN)
    day, time = since.date().isoformat(), f"{since:%H:%M}"
    return conn.execute(
        "SELECT * FROM bookings WHERE tenant_id = ? AND phone = ? AND status = 'booked'"
        " AND (date > ? OR (date = ? AND time >= ?)) ORDER BY date, time",
        (conn.tid, phone, day, day, time),
    ).fetchall()


def set_status(conn: db.Conn, booking_id: int, status: str) -> None:
    if status not in STATUSES:
        raise BookingError("VALIDATION", f"Unknown status {status}")
    row = get(conn, booking_id)
    if not row:
        raise BookingError("NOT_FOUND", "No such booking")
    try:
        with conn:
            changed = conn.execute(
                "UPDATE bookings SET status = ?, updated_at = ? WHERE tenant_id = ? AND id = ?"
                " AND status != ?",
                (status, db.stamp(), conn.tid, booking_id, status),
            ).rowcount
            if changed == 1:
                analytics.record(conn, "booking_status", commit=False)
    except db.Conflict as e:
        raise BookingError("SLOT_TAKEN", "Another booking now holds that slot") from e


def cancel(conn: db.Conn, booking_id: int) -> db.Row:
    row = get(conn, booking_id)
    if not row or row["status"] != "booked":
        raise BookingError("NOT_FOUND", "No active booking to cancel")
    set_status(conn, booking_id, "cancelled")
    return row


def reschedule(
    conn: db.Conn,
    s: dict,
    booking_id: int,
    resource_id: str,
    d: date,
    time: str,
) -> int:
    """Book the new slot and cancel the old one in one transaction. Returns the new booking id."""
    old = get(conn, booking_id)
    if not old or old["status"] != "booked":
        raise BookingError("NOT_FOUND", "No active booking to move")
    try:
        new_id = book(
            conn,
            s,
            resource_id,
            d,
            time,
            old["name"],
            old["phone"],
            old["source"],
            old["reason"],
            old["call_id"],
            _commit=False,
            _event="booking_status",  # a move, not a new booking
        )
        moved = conn.execute(
            "UPDATE bookings SET status = 'cancelled', updated_at = ?"
            " WHERE tenant_id = ? AND id = ? AND status = 'booked'",
            (db.stamp(), conn.tid, booking_id),
        ).rowcount
        if moved != 1:  # moved or cancelled by someone else just now: don't keep both
            raise BookingError("NOT_FOUND", "No active booking to move")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return new_id


def add_block(
    conn: db.Conn,
    d: date,
    kind: str,
    source: str,
    resource_id: str | None = None,
    start: str | None = None,
    end: str | None = None,
) -> int:
    with conn:
        row = conn.execute(
            'INSERT INTO blocks (tenant_id, resource_id, date, start, "end", kind, source, created_at)'
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (conn.tid, resource_id, d.isoformat(), start, end, kind, source, db.stamp()),
        ).fetchone()
    return row["id"]


def remove_block(conn: db.Conn, block_id: int) -> bool:
    with conn:
        cur = conn.execute(
            "DELETE FROM blocks WHERE tenant_id = ? AND id = ?", (conn.tid, block_id)
        )
    return cur.rowcount == 1


def list_blocks(conn: db.Conn, from_date: date | None = None) -> list[dict]:
    since = (from_date or config.now().date()).isoformat()
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM blocks WHERE tenant_id = ? AND date >= ? ORDER BY date, id",
            (conn.tid, since),
        )
    ]


def affected_bookings(
    conn: db.Conn,
    s: dict,
    d: date,
    resource_id: str | None,
    start: str | None = None,
    end: str | None = None,
) -> list[db.Row]:
    """Active bookings a new block would cover."""
    rows = conn.execute(
        "SELECT * FROM bookings WHERE tenant_id = ? AND date = ? AND status = 'booked'",
        (conn.tid, d.isoformat()),
    ).fetchall()
    fake = [{"resource_id": resource_id, "start": start, "end": end}]
    step = int(s["slot_min"])
    return [r for r in rows if _blocking(fake, r["resource_id"], r["time"], step)]


def as_datetime(d: date, time: str) -> datetime:
    h, m = map(int, time.split(":"))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=config.IST)
