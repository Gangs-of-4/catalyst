"""Outbound WhatsApp to the clinic's command numbers: urgent alerts, callbacks, summaries (C6, C10)."""

from ...core import db, tenancy
from ...core import phone as ph
from ...core import settings as cs
from ...providers.messaging import twilio_whatsapp


def recipients(conn: db.Conn, s: dict) -> list[str]:
    """The owner's number and every listed one: the same numbers that can give commands."""
    return tenancy.whatsapp_numbers(s, tenancy.get(conn, conn.tid)["owner_whatsapp"])


def broadcast(conn: db.Conn, s: dict, body: str) -> int:
    """Send to every recipient. Returns how many sends succeeded."""
    return sum(twilio_whatsapp.send(n, body) for n in recipients(conn, s))


def inbox_alert_text(item: dict) -> str:
    urgent = bool(item.get("urgent"))
    if item["kind"] == "escalation":
        head = "🔴 URGENT: patient call needs a doctor"
    elif urgent:
        head = "🔴 URGENT callback"
    else:
        head = "Callback requested"
    lines = (item.get("note") or item.get("reason") or "").strip().splitlines()
    summary = "\n".join(line.strip() for line in lines if line.strip())[:220]
    who = f"Name: {item.get('name') or 'not given'}  Phone: {ph.spoken(item.get('phone')) or 'not given'}"
    return f"{head}\n{who}\n{summary}\nDesk par 'Mark done' karein."


def alert_for_inbox(conn: db.Conn, item_id: int) -> int:
    row = conn.execute(
        "SELECT * FROM inbox WHERE tenant_id = ? AND id = ?", (conn.tid, item_id)
    ).fetchone()
    if not row:
        return 0
    return broadcast(conn, cs.load(conn), inbox_alert_text(dict(row)))
