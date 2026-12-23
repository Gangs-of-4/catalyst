"""Admin pages' API for our team (contracts.md §6.1–§6.2, Phase 2 M7): every business's usage
evidence (counts only), and the feedback log with decisions.

Admin login is one shared password (ADMIN_PASSWORD; unset = no admin), its own cookie and session
kind. These routes read across businesses, so they use unchecked connections: the cross-business
admin counts the tenancy guard documents as allowed.
"""

import csv
import io
import re
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from .. import accounts, analytics
from ..core import db, tenancy
from . import sync, try_page
from .deps import cookie_secure, require_csrf_header
from .errors import ApiError
from .feedback import TYPES

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_csrf_header)])
DECISIONS = ("shipped", "in_progress", "planned", "wont_do")
DECISION_WORDS = {
    "shipped": "Shipped",
    "in_progress": "In progress",
    "planned": "Planned",
    "wont_do": "Won't do",
}
TYPE_WORDS = {
    "bug": "Bug",
    "feature": "Feature",
    "usability": "Usability",
    "data_integration": "Data / integration",
    "pricing_business": "Pricing / business",
}
FEEDBACK_COLUMNS = (
    "Date",
    "Partner and person",
    "What they said",
    "Type",
    "Decision",
    "Shipped on",
    "Evidence",
    "Partner's reaction",
)


def require_admin(request: Request) -> None:
    conn = db.connect_unchecked()
    try:
        ok = accounts.is_admin(conn, request.cookies.get(accounts.ADMIN_COOKIE))
    finally:
        conn.close()
    if not ok:
        raise ApiError(401, "UNAUTHENTICATED", "Please log in as admin to continue.")


def _client(request: Request) -> str:
    """The caller's address for the admin lockout: the **last** X-Forwarded-For hop, the one our
    host's proxy appended (a caller can put anything in the earlier hops), else the socket
    address. Everyone who comes through the Vercel rewrite shares Vercel's address here; the
    global cap and the 16-character minimum are what stop guessing."""
    hops = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    return hops[-1] if hops else (request.client.host if request.client else "unknown")


class AdminLoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


@router.post("/login")
def admin_login(body: AdminLoginIn, request: Request, response: Response) -> dict:
    conn = db.connect_unchecked()
    try:
        cookie = accounts.admin_login(conn, body.password, _client(request))
    except accounts.Locked:
        raise ApiError(
            429, "LOCKED", "Too many wrong passwords. Try again in 15 minutes."
        ) from None
    except accounts.BadLogin:
        raise ApiError(401, "UNAUTHENTICATED", "That password isn't right.") from None
    finally:
        conn.close()
    response.set_cookie(
        accounts.ADMIN_COOKIE,
        cookie,
        max_age=accounts.ADMIN_HOURS * 3600,
        httponly=True,
        secure=cookie_secure(request),
        samesite="lax",
        path="/",
    )
    return {"ok": True}


class SyncAgentsIn(BaseModel):
    only: list[str] | None = Field(default=None, max_length=500)


@router.post("/sync-agents", dependencies=[Depends(require_admin)])
def sync_agents(body: SyncAgentsIn | None = None) -> dict:
    """Push every business's prompt, voice and webhook URL to Vapi. Run once after a deploy that
    changes PUBLIC_URL; serverless hosts don't sync at startup (issue #71). If `not_done` isn't
    empty, send those ids back as `only`."""
    return sync.sync_all_agents(body.only if body else None)


@router.get("/businesses", dependencies=[Depends(require_admin)])
def businesses() -> dict:
    conn = db.connect_unchecked()
    try:
        return {"businesses": analytics.businesses(conn)}
    finally:
        conn.close()


@router.get("/overview", dependencies=[Depends(require_admin)])
def overview(scope: str = "real") -> dict:
    """The dashboard (issue #56): `real` and `demo` totals, plus features and day by day for
    `scope` (`real`, `demo` or `all`)."""
    if scope not in analytics.SCOPES:
        raise ApiError(
            422,
            "VALIDATION",
            "Scope must be real, demo or all.",
            {"scope": "real, demo or all"},
        )
    conn = db.connect_unchecked()
    try:
        return analytics.overview(conn, scope)
    finally:
        conn.close()


@router.get("/businesses/{tenant_id}", dependencies=[Depends(require_admin)])
def business_detail(tenant_id: str) -> dict:
    conn = db.connect_unchecked()
    try:
        found = analytics.business_detail(conn, tenant_id)
    finally:
        conn.close()
    if found is None:
        raise ApiError(404, "NOT_FOUND", "No such business.")
    return found | {"voice_stack": _voice_stack(tenant_id)}


def _voice_stack(tenant_id: str) -> str:
    conn = db.connect_unchecked()
    try:
        return tenancy.voice_stack(conn.for_tenant(tenant_id))
    finally:
        conn.close()


@router.get("/voice-status", dependencies=[Depends(require_admin)])
def voice_status() -> dict:
    """Our own voice service as the team sees it (issue #86): set up, answering, Sarvam ok or
    failing, credit ok, low or unknown. The admin page shows a banner from this."""
    if not try_page.own_stack_ready():
        return {"configured": False}
    h = try_page.voice_service_health()
    return {
        "configured": True,
        "reachable": h is not None,
        "sarvam": (h or {}).get("sarvam", "unknown"),
        "credit": (h or {}).get("credit", "unknown"),
        "calls": (h or {}).get("calls", 0),
    }


class VoiceStackIn(BaseModel):
    voice_stack: Literal["vapi", "own"]


@router.put("/businesses/{tenant_id}/voice-stack", dependencies=[Depends(require_admin)])
def set_voice_stack(tenant_id: str, body: VoiceStackIn) -> dict:
    """Move one business between Vapi and our own voice stack (ADR-0040, issue #85). Team only:
    voice-stack.md V8 moves the demo first, then one partner, then all. `vapi` moves it back, and
    always works. `own` is refused while the voice service isn't set up, because the business's call
    button would just disappear."""
    conn = db.connect_unchecked()
    try:
        if tenancy.get(conn, tenant_id) is None:
            raise ApiError(404, "NOT_FOUND", "No such business.")
        if body.voice_stack == "own" and not try_page.own_stack_ready():
            raise ApiError(
                503,
                "VOICE_NOT_CONFIGURED",
                "Set VOICE_SERVICE_URL and VOICE_TOKEN_SECRET before moving a business to our"
                " own stack.",
            )
        tenancy.set_voice_stack(conn.for_tenant(tenant_id), body.voice_stack)
    finally:
        conn.close()
    return {"voice_stack": body.voice_stack}


@router.get("/businesses/{tenant_id}/usage.csv", dependencies=[Depends(require_admin)])
def usage_csv(tenant_id: str) -> Response:
    conn = db.connect_unchecked()
    try:
        t = tenancy.get(conn, tenant_id)
        if t is None:
            raise ApiError(404, "NOT_FOUND", "No such business.")
        text = analytics.usage_csv(conn.for_tenant(tenant_id))
    finally:
        conn.close()
    name = re.sub(r"[^a-z0-9]+", "-", t["public_id"].lower()).strip("-") or "business"
    return Response(
        text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="usage-{name}.csv"'},
    )


def _cell(value) -> str:
    """A CSV cell that a spreadsheet won't run: text starting with = + - @ tab or CR gets a
    leading apostrophe (owners write these fields; the CSV goes into the team's Google Sheet)."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _feedback_rows(conn: db.Conn, feedback_id: int | None = None) -> list[dict]:
    sql = "SELECT f.*, t.name AS business FROM feedback f JOIN tenants t ON t.id = f.tenant_id"
    params: tuple = ()
    if feedback_id is not None:
        sql += " WHERE f.id = ?"
        params = (feedback_id,)
    rows = conn.execute(sql + " ORDER BY f.created_at DESC, f.id DESC", params).fetchall()
    return [dict(r) for r in rows]


@router.get("/feedback", dependencies=[Depends(require_admin)])
def feedback_list() -> dict:
    conn = db.connect_unchecked()
    try:
        return {"feedback": _feedback_rows(conn), "types": TYPES, "decisions": DECISIONS}
    finally:
        conn.close()


class DecisionIn(BaseModel):
    decision: str | None = None
    decision_reason: str = Field(default="", max_length=500)
    shipped_on: str | None = None
    evidence_url: str = Field(default="", max_length=500)
    partner_reaction: str = Field(default="", max_length=1000)


@router.put("/feedback/{feedback_id}", dependencies=[Depends(require_admin)])
def feedback_decide(feedback_id: int, body: DecisionIn) -> dict:
    fields: dict[str, str] = {}
    if body.decision is not None and body.decision not in DECISIONS:
        fields["decision"] = f"Decision must be one of: {', '.join(DECISIONS)}."
    if body.decision == "wont_do" and not body.decision_reason.strip():
        fields["decision_reason"] = "Say why it won't be done."
    shipped_on = None
    if body.shipped_on:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", body.shipped_on):
                raise ValueError
            shipped_on = date.fromisoformat(body.shipped_on).isoformat()
        except ValueError:
            fields["shipped_on"] = "Shipped on must look like 2026-11-15."
    if body.evidence_url and not re.fullmatch(r"https://\S+", body.evidence_url.strip()):
        fields["evidence_url"] = "Evidence must be a link starting with https://."
    if fields:
        raise ApiError(422, "VALIDATION", " ".join(fields.values()), fields)
    conn = db.connect_unchecked()
    try:
        with conn:
            n = conn.execute(
                "UPDATE feedback SET decision = ?, decision_reason = ?, shipped_on = ?,"
                " evidence_url = ?, partner_reaction = ? WHERE id = ?",
                (
                    body.decision,
                    body.decision_reason.strip() or None,
                    shipped_on,
                    body.evidence_url.strip() or None,
                    body.partner_reaction.strip() or None,
                    feedback_id,
                ),
            ).rowcount
        if n != 1:
            raise ApiError(404, "NOT_FOUND", "No such feedback.")
        row = _feedback_rows(conn, feedback_id)[0]
    finally:
        conn.close()
    return row


@router.get("/feedback.csv", dependencies=[Depends(require_admin)])
def feedback_csv() -> Response:
    """Newest first, in the columns of the team's feedback Google Sheet (contracts.md §6.2)."""
    conn = db.connect_unchecked()
    try:
        rows = _feedback_rows(conn)
    finally:
        conn.close()
    buf = io.StringIO()
    out = csv.writer(buf, lineterminator="\n")
    out.writerow(FEEDBACK_COLUMNS)
    for r in rows:
        decision = DECISION_WORDS.get(r["decision"] or "", "")
        if r["decision"] == "wont_do" and r["decision_reason"]:
            decision += f": {r['decision_reason']}"
        out.writerow(
            [
                _cell(x)
                for x in (
                    r["created_at"][:10],
                    f"{r['business']} — {r['person_name']} ({r['person_role']})",
                    r["text"],
                    TYPE_WORDS.get(r["type"], r["type"]),
                    decision,
                    r["shipped_on"],
                    r["evidence_url"],
                    r["partner_reaction"],
                )
            ]
        )
    return Response(
        buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="feedback.csv"'},
    )
