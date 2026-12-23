"""The scheduled tick (ADR-0044, pilot-ready plan D-6).

The backend runs on Vercel, where nothing runs between requests, so a Cloudflare Worker Cron Trigger
calls `POST /api/internal/tick` every few minutes and this runs the scheduled jobs: later the
reminders (C9), the repeating urgent alerts (C6) and the weekly summary (C10). Each job is a plain
function of an unchecked connection (D7), registered in `JOBS`, and must be safe to run twice.

A tick that comes much later than expected is logged as missed, so a stopped cron shows up.
"""

from collections.abc import Callable
from datetime import datetime

from ..core import config, db
from ..core.config import env
from ..core.log import log

TICK_EVERY_S = 300  # the Worker's cron, "*/5 * * * *"
LAST_TICK = "last_tick"

# (name, job). Each job takes an unchecked connection and works across businesses itself.
JOBS: list[tuple[str, Callable[[db.Conn], None]]] = []


def every_s() -> int:
    raw = env("TICK_EVERY_S")
    return int(raw) if raw.isdigit() and int(raw) > 0 else TICK_EVERY_S


def last_tick(conn: db.Conn) -> datetime | None:
    row = conn.execute("SELECT value FROM ops_state WHERE key = ?", (LAST_TICK,)).fetchone()
    try:
        return datetime.fromisoformat(row["value"]) if row else None
    except ValueError:
        return None


def run(conn: db.Conn, jobs: list[tuple[str, Callable[[db.Conn], None]]] | None = None) -> dict:
    """One tick: note it, say if ticks were missed, then run every job. Never raises for a job."""
    now = config.now()
    before = last_tick(conn)
    gap = (now - before).total_seconds() if before else None
    expected = every_s()
    late = gap is not None and gap > 2 * expected
    if late:
        log.warning(
            "tick: %d min since the last tick, about %d missed",
            gap // 60,
            int(gap // expected) - 1,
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
            ran[name] = "ok"
        except Exception as e:  # the type only: one broken job mustn't stop the others
            log.error("tick: job %s failed: %s", name, type(e).__name__)
            ran[name] = "failed"
    return {"ok": True, "late_by_s": int(gap - expected) if late else 0, "jobs": ran}
