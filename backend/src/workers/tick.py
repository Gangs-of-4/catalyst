"""The scheduled tick (ADR-0044, pilot-ready plan D-6).

The backend runs on Vercel, where nothing runs between requests, so a Cloudflare Worker Cron Trigger
calls `POST /api/internal/tick` and this runs the scheduled jobs: later the reminders (C9), the
repeating urgent alerts (C6) and the weekly summary (C10). Each job is a plain function of an
unchecked connection (D7), registered in `JOBS`, and must be safe to run twice.

**How often:** every 15 minutes in the day (08:30–21:15 IST) and every hour at night. Each tick
wakes the Neon database for a few minutes, and Neon's free plan has a monthly compute allowance
(review on #104), so the tick can't run every 5 minutes around the clock.

A tick that comes more than 1.5 intervals after the last one is logged as missed, so a stopped cron
shows up. Around the day/night switch the longer interval counts, so the switch itself isn't "missed".
"""

from collections.abc import Callable
from datetime import datetime, time

from ..core import config, db
from ..core.config import env
from ..core.log import log

DAY_EVERY_S, NIGHT_EVERY_S = 900, 3600  # the Worker's two crons (frontend/wrangler.jsonc)
DAY_FROM, DAY_TO = time(8, 30), time(21, 15)  # IST; the day cron is 03:00–15:45 UTC
LATE_AFTER = 1.5  # intervals
LAST_TICK = "last_tick"

# (name, job). Each job takes an unchecked connection and works across businesses itself.
JOBS: list[tuple[str, Callable[[db.Conn], None]]] = []


def _seconds(name: str, default: int) -> int:
    raw = env(name)
    return int(raw) if raw.isdigit() and int(raw) > 0 else default


def interval_s(at: datetime) -> int:
    """How often a tick is due at this moment: day or night (IST)."""
    clock = at.astimezone(config.IST).time()
    if DAY_FROM <= clock <= DAY_TO:
        return _seconds("TICK_DAY_S", DAY_EVERY_S)
    return _seconds("TICK_NIGHT_S", NIGHT_EVERY_S)


def last_tick(conn: db.Conn) -> datetime | None:
    row = conn.execute("SELECT value FROM ops_state WHERE key = ?", (LAST_TICK,)).fetchone()
    try:
        return datetime.fromisoformat(row["value"]) if row else None
    except ValueError:
        return None


def run(conn: db.Conn, jobs: list[tuple[str, Callable[[db.Conn], None]]] | None = None) -> dict:
    """One tick: note it, say if one or more were missed, then run every job. A failing job's
    writes are rolled back, so they can't be saved by the next job or break it."""
    now = config.now()
    before = last_tick(conn)
    late_by = 0
    if before is not None:
        gap = (now - before).total_seconds()
        expected = max(interval_s(before), interval_s(now))  # the switch isn't a miss
        if gap > LATE_AFTER * expected:
            late_by = int(gap - expected)
            log.warning(
                "tick: %d min since the last tick, about %d missed",
                gap // 60,
                max(1, int(gap // expected) - 1),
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
