"""The scheduled tick (ADR-0044, pilot-ready plan D-6).

The backend runs on Vercel, where nothing runs between requests, so a Cloudflare Worker Cron Trigger
calls `POST /api/internal/tick` and this runs the scheduled jobs: later the reminders (C9), the
repeating urgent alerts (C6) and the weekly summary (C10). Each job is a plain function of an
unchecked connection (D7), registered in `JOBS`, and must be safe to run twice.

**How often:** every 15 minutes in the day (08:30–21:15 IST) and every hour at night. Each tick
wakes the Neon database for a few minutes, and Neon's free plan has a monthly compute allowance
(review on #104), so the tick can't run every 5 minutes around the clock. The tick is also the
fastest anything scheduled can repeat, an urgent alert included.

**Missed ticks:** from the last tick, the schedule says when the next one was due. A tick that comes
more than 5 minutes after that is late, and the schedule's slots in between are the missed ones, so
a stopped cron shows up at any hour, the day/night switch included (review on #104).
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from ..core import config, db
from ..core.log import log

# The Worker's crons in frontend/wrangler.jsonc, in UTC: keep the two in step.
DAY_HOURS_UTC = range(3, 16)  # every 15 minutes, 03:00-15:45 UTC = 08:30-21:15 IST
NIGHT_HOURS_UTC = (16, 17, 18, 19, 20, 21, 22, 23, 0, 1, 2)  # at :30 = 22:00-08:00 IST, hourly
GRACE_S = 300  # a cron tick can come a little late; this much isn't a miss
LAST_TICK = "last_tick"

# (name, job). Each job takes an unchecked connection and works across businesses itself.
JOBS: list[tuple[str, Callable[[db.Conn], None]]] = []


def is_slot(at: datetime) -> bool:
    """Whether a cron tick is due at this minute."""
    utc = at.astimezone(UTC)
    if utc.hour in DAY_HOURS_UTC:
        return utc.minute % 15 == 0
    return utc.hour in NIGHT_HOURS_UTC and utc.minute == 30


def next_slot(after: datetime) -> datetime:
    """The first tick due strictly after `after` (minute precision). Never more than an hour off."""
    t = after.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(24 * 60):
        if is_slot(t):
            return t
        t += timedelta(minutes=1)
    raise ValueError("no tick slot in a day")  # only if the schedule constants are broken


def missed_slots(before: datetime, now: datetime) -> int:
    """Slots due after the last tick that are more than the grace older than now."""
    count, t = 0, next_slot(before)
    while t < now - timedelta(seconds=GRACE_S):
        count += 1
        t = next_slot(t)
    return count


def last_tick(conn: db.Conn) -> datetime | None:
    row = conn.execute("SELECT value FROM ops_state WHERE key = ?", (LAST_TICK,)).fetchone()
    try:
        return datetime.fromisoformat(row["value"]) if row else None
    except ValueError:
        return None


def run(conn: db.Conn, jobs: list[tuple[str, Callable[[db.Conn], None]]] | None = None) -> dict:
    """One tick: note it, say if any were missed, then run every job. A failing job's writes are
    rolled back, so they can't be saved by the next job or break it."""
    now = config.now()
    before = last_tick(conn)
    late_by = 0
    if before is not None:
        due = next_slot(before)
        if (now - due).total_seconds() > GRACE_S:
            late_by = int((now - due).total_seconds())
            log.warning(
                "tick: %d min since the last tick, about %d missed",
                (now - before).total_seconds() // 60,
                missed_slots(before, now),
            )
    with conn:
        conn.execute(
            "INSERT INTO ops_state (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (LAST_TICK, now.isoformat(timespec="seconds"), db.stamp()),
        )
    ran: dict[str, str] = {}
    for name, job in JOBS if jobs is None else jobs:
        try:
            job(conn)
            conn.commit()
            ran[name] = "ok"
        except Exception as e:  # the type only: one broken job mustn't stop the others
            conn.rollback()  # its half-done writes go, and an aborted Postgres transaction ends
            log.error("tick: job %s failed: %s", name, type(e).__name__)
            ran[name] = "failed"
    return {"ok": True, "late_by_s": late_by, "jobs": ran}
