"""The voice service's own health, and the team's alerts when Sarvam fails or its credit runs low
(task V7, issue #86). No Pipecat in here, so it is tested in the main test run.

- Alerts go to the team's WhatsApp numbers (`TEAM_ALERT_WHATSAPP`, comma-separated) and to the log,
  at most once an hour per kind, and never carry a caller's words, name or number.
  WhatsApp may refuse a free-form message to a number that hasn't written to us in 24 hours
  (VERIFY; the Twilio sandbox works the same way), so the log line is the one that always lands.
  Real WhatsApp needs an approved utility template for these alerts (D5).
- Sarvam has no balance API (VERIFY), so "credit low" counts what our calls cost (`voice_spend`)
  against what the team prepaid (`SARVAM_PREPAID_RUPEES` since `SARVAM_PREPAID_SINCE`).
"""

import threading
import time
from datetime import date

from ....core import db
from ....core import phone as ph
from ....core.config import env
from ....core.log import log
from ...messaging import twilio_whatsapp

ALERT_EVERY_S = 3600  # the same kind of alert at most once an hour
FAILING_FOR_S = 600  # a Sarvam failure in the last 10 minutes means "failing"
LOW_CREDIT_RUPEES = 200.0

_lock = threading.Lock()
_last_failure = 0.0
_last_alert: dict[str, float] = {}


def team_numbers() -> list[str]:
    """The team's alert numbers in E.164. Badly written ones are skipped, not sent to."""
    raw = [n.strip() for n in env("TEAM_ALERT_WHATSAPP").split(",") if n.strip()]
    return [n for n in (ph.normalize(r) for r in raw) if n]


def team_alert(kind: str, text: str, now: float | None = None) -> int:
    """Tell the team, once an hour per `kind`. Returns how many WhatsApp messages went out."""
    now = time.time() if now is None else now
    with _lock:
        if kind in _last_alert and now - _last_alert[kind] < ALERT_EVERY_S:
            return 0
        _last_alert[kind] = now
    log.error("voice: team alert %s", kind)  # the kind only: `text` is for the team's phones
    sent = 0
    for number in team_numbers():
        try:
            sent += bool(twilio_whatsapp.send(number, text))
        except Exception as e:  # an alert that fails must never break a call
            log.error("voice: team alert %s not sent: %s", kind, type(e).__name__)
    return sent


def sarvam_failed(
    what: str, call_id: str, now: float | None = None, *, heard: bool, callback: bool
) -> None:
    """A Sarvam part (ear, brain or voice) stopped working during a call. `heard`: the caller heard
    the apology. `callback`: an urgent callback was logged (a web call has no number to ring)."""
    global _last_failure
    now = time.time() if now is None else now
    with _lock:
        _last_failure = now
    team_alert(
        "sarvam_down",
        f"Catalyst voice: Sarvam's {what} stopped working during call {call_id}. The caller"
        f" {'heard' if heard else 'did NOT hear'} the apology, and"
        f" {'an urgent callback was logged' if callback else 'no callback was logged'}."
        " Check the Sarvam key and credit.",
        now,
    )


def status(now: float | None = None) -> str:
    """`failing` while a Sarvam failure is recent, else `ok`."""
    now = time.time() if now is None else now
    with _lock:
        return "failing" if _last_failure and now - _last_failure < FAILING_FOR_S else "ok"


def record_spend(conn: db.Conn, call_id: str, rupees: float) -> None:
    """What one call cost. `conn` is scoped to the call's business. Saving it twice keeps one row."""
    with conn:
        conn.execute(
            "INSERT INTO voice_spend (call_id, tenant_id, rupees, created_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (call_id) DO UPDATE SET rupees = excluded.rupees",
            (call_id, conn.tid, round(max(rupees, 0.0), 4), db.stamp()),
        )


def _number(name: str) -> float | None:
    try:
        return float(env(name))
    except ValueError:
        return None


def credit_left(conn: db.Conn) -> float | None:
    """Prepaid minus spent since the top-up, across every business. None when the team hasn't set
    `SARVAM_PREPAID_RUPEES` and `SARVAM_PREPAID_SINCE` (YYYY-MM-DD). `conn` is unchecked."""
    prepaid, since = _number("SARVAM_PREPAID_RUPEES"), env("SARVAM_PREPAID_SINCE")
    try:
        date.fromisoformat(since)
    except ValueError:
        return None
    if prepaid is None:
        return None
    # Every business's spend together: the one cross-business sum the tenancy guard allows here.
    row = conn.execute(
        "SELECT COALESCE(SUM(rupees), 0) FROM voice_spend WHERE created_at >= ?", (since,)
    ).fetchone()
    return prepaid - float(row[0])


def check_credit(conn: db.Conn, now: float | None = None) -> str:
    """`low`, `ok` or `unknown`, and tell the team once an hour while it's low. `conn` is unchecked."""
    left = credit_left(conn)
    if left is None:
        return "unknown"
    limit = _number("SARVAM_LOW_CREDIT_RUPEES")
    if left >= (LOW_CREDIT_RUPEES if limit is None else limit):
        return "ok"
    team_alert(
        "sarvam_low_credit",
        f"Catalyst voice: about Rs {max(left, 0):.0f} of Sarvam credit is left, by our own count."
        " Top it up, then update SARVAM_PREPAID_RUPEES and SARVAM_PREPAID_SINCE.",
        now,
    )
    return "low"
