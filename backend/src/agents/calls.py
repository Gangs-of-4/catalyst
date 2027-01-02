"""One row per call: flags raised by tools, outcome and report when the call ends (C10)."""

import json
import re
from dataclasses import dataclass
from datetime import datetime

from .. import analytics
from ..core import config, db, tenancy
from ..orders import catalog
from ..safety import post_call
from ..verticals import loader

FLAGS = ("booked", "changed", "escalated", "callback")


def touch(conn: db.Conn, call_id: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO calls (tenant_id, id, started_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            (conn.tid, call_id, db.stamp()),
        )


def flag(conn: db.Conn, call_id: str | None, name: str) -> None:
    if not call_id or name not in FLAGS:
        return
    touch(conn, call_id)
    with conn:
        conn.execute(
            f"UPDATE calls SET {name} = {name} + 1 WHERE tenant_id = ? AND id = ?",
            (conn.tid, call_id),
        )


def outcome(row: db.Row | dict, user_spoke: bool) -> str:
    for name in ("escalated", "booked", "changed", "callback"):
        if row[name]:
            return name
    return "answered" if user_spoke else "hung_up"


def _transcript(message: dict) -> tuple[str, list[str], list[str]]:
    """Plain transcript plus assistant and user lines, from whichever fields Vapi sent."""
    artifact = message.get("artifact") or {}
    transcript = artifact.get("transcript") or message.get("transcript") or ""
    msgs = artifact.get("messages") or message.get("messages") or []
    assistant, user = [], []
    for m in msgs if isinstance(msgs, list) else []:
        if not isinstance(m, dict):
            continue
        role, text = m.get("role"), m.get("message") or m.get("content") or ""
        if role in ("assistant", "bot") and isinstance(text, str):
            assistant.append(text)
        elif role == "user" and isinstance(text, str):
            user.append(text)
    if not msgs and isinstance(transcript, str):
        for line in transcript.splitlines():
            head, _, text = line.partition(":")
            if head.strip().lower() in ("ai", "assistant", "bot"):
                assistant.append(text.strip())
            elif head.strip().lower() in ("user", "customer"):
                user.append(text.strip())
    return (transcript if isinstance(transcript, str) else json.dumps(transcript)), assistant, user


_UP_TO_STRENGTH = re.compile(r"[^\W\d].*?\d\s*(mg|ml|mcg)\b(?=.*\w)", re.IGNORECASE)


def catalogue_terms(conn: db.Conn) -> tuple[list[str], bool]:
    """(product names and pack sizes the agent may say, whether this business sells products)."""
    t = tenancy.get(conn, conn.tid)
    if t is None or "orders" not in loader.modules(t["template"]):
        return [], False
    products = catalog.list_products(conn, include_inactive=True)
    terms = [x for p in products for x in (p["name"], p["pack_size"])]
    # "Paracetamol 500 mg" for "Paracetamol 500 mg tablets": people leave out the last word. Only
    # naming it is excused; advice about it is still caught.
    short = (_UP_TO_STRENGTH.match(p["name"]) for p in products)
    return terms + [m[0] for m in short if m], True


@dataclass
class Report:
    """A finished call, whichever voice stack ran it."""

    transcript: str
    assistant_lines: list[str]
    user_spoke: bool
    ended_reason: str | None = None
    summary: str | None = None
    recording_url: str | None = None
    started_at: str | None = None  # None keeps the time of the first `touch`
    ended_at: str | None = None  # None keeps an earlier report's time, else means now


def finish(conn: db.Conn, call_id: str, r: Report) -> str:
    """Save a finished call: transcript, outcome and the after-call safety scan. Returns the outcome.
    A repeated report overwrites the first, and is counted once."""
    touch(conn, call_id)
    hits = post_call.scan(r.assistant_lines, *catalogue_terms(conn))
    row = conn.execute(
        "SELECT * FROM calls WHERE tenant_id = ? AND id = ?", (conn.tid, call_id)
    ).fetchone()
    result = outcome(row, r.user_spoke)
    ended = r.ended_at or row["ended_at"] or db.stamp()
    with conn:
        first_report = (
            conn.execute(
                "UPDATE calls SET ended_at = ? WHERE tenant_id = ? AND id = ? AND ended_at IS NULL",
                (ended, conn.tid, call_id),
            ).rowcount
            == 1
        )
        conn.execute(
            "UPDATE calls SET ended_at = ?, outcome = ?, ended_reason = ?, summary = ?, transcript = ?,"
            " recording_url = ?, safety_review = ?, safety_hits = ? WHERE tenant_id = ? AND id = ?",
            (
                ended,
                result,
                r.ended_reason,
                r.summary,
                r.transcript,
                r.recording_url,
                int(bool(hits)),
                json.dumps(hits, ensure_ascii=False) if hits else None,
                conn.tid,
                call_id,
            ),
        )
        if first_report:  # a repeated report, even a simultaneous one, counts once
            analytics.record(conn, "call_ended", commit=False)
        if r.started_at:
            conn.execute(
                "UPDATE calls SET started_at = ? WHERE tenant_id = ? AND id = ?",
                (r.started_at, conn.tid, call_id),
            )
    return result


def _ist(value: object) -> str | None:
    """Vapi's UTC time as `db.stamp()` text, so a call counts on its IST day and sorts with the
    others. None for anything that isn't a time with an offset."""
    try:
        t = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    if t is None or t.tzinfo is None:
        return None
    return t.astimezone(config.IST).isoformat(timespec="seconds")


def end_of_call(conn: db.Conn, message: dict) -> str | None:
    """Vapi's end-of-call report (contracts.md §1.10)."""
    call = message.get("call") or {}
    call_id = call.get("id")
    if not call_id:
        return None
    transcript, assistant_lines, user_lines = _transcript(message)
    artifact = message.get("artifact") or {}
    analysis = message.get("analysis") or {}
    return finish(
        conn,
        call_id,
        Report(
            transcript=transcript,
            assistant_lines=assistant_lines,
            user_spoke=bool(user_lines) or "user:" in transcript.lower(),
            ended_reason=message.get("endedReason") or call.get("endedReason"),
            summary=analysis.get("summary") or message.get("summary"),
            recording_url=artifact.get("recordingUrl") or message.get("recordingUrl"),
            started_at=_ist(message.get("startedAt")),
            ended_at=_ist(message.get("endedAt") or call.get("endedAt")),
        ),
    )
