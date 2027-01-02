"""The public, per-business test page's API (contracts.md §6.1, issue #24): page info, the call-cap
check before a web call, and the live register or order board.

Public: no login. The business comes from `public_id`. Names are masked and phone numbers never
leave this module.
"""

import time
from collections.abc import Iterator
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends

from ..core import call_token, config, db, tenancy
from ..core import settings as cs
from ..core.config import env
from ..core.log import log
from ..orders import service as orders
from ..providers.voice_orchestrator import vapi
from ..verticals import loader
from .deps import require_csrf_header
from .errors import ApiError
from .public import mask, masked_days
from .sync import uses_env_assistant

router = APIRouter(dependencies=[Depends(require_csrf_header)])

CALL_EVENT = "web_call_started"
DEMO_CALLS_PER_DAY = 20
CALLS_PER_BUSINESS_PER_DAY = 10


def get_public_conn(public_id: str) -> Iterator[db.Conn]:
    """A connection scoped to the business named in the URL. Unknown id is 404 (these pages are
    meant to be shared, so there is nothing to hide about which ids exist)."""
    conn = db.connect()
    try:
        t = tenancy.by_public_id(conn, public_id)
        if t is None:
            raise ApiError(404, "NOT_FOUND", "We couldn't find that business. Check the link.")
        yield conn.for_tenant(t["id"])
    finally:
        conn.close()


def voice_service_url() -> str:
    """Our own voice service's base URL (ADR-0040), or "" when it isn't set up."""
    return env("VOICE_SERVICE_URL").rstrip("/")


def safe_service_url(url: str) -> bool:
    """https, or http only on this computer: the web page can't call anything else (mixed content).
    The page checks it too (`safeVoiceUrl`); checking here first means a wrong address never uses up
    a daily call (review on #102)."""
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    local = u.hostname in ("localhost", "127.0.0.1", "::1")
    return bool(u.hostname) and (u.scheme == "https" or (u.scheme == "http" and local))


def own_stack_ready() -> bool:
    """Both settings our own voice stack needs: where the service is (a safe address), and the
    token secret."""
    return safe_service_url(voice_service_url()) and call_token.configured()


HEALTH_TTL_S = 30  # how long the voice service's last answer is trusted
_health: dict = {"at": float("-inf"), "body": None, "up": None}


def _is_up(body: dict | None) -> bool:
    return bool(body and body.get("ok") is True) and body.get("sarvam") != "failing"


def voice_service_health() -> dict | None:
    """The voice service's `/healthz` (`{ok, calls, sarvam, credit, apology}`), or None when it
    doesn't answer. Asked at most every 30 s, with a 2 s limit, so a down service never slows the
    page; a failed answer is trusted for those 30 s too. Logged only when up/down changes."""
    now = time.monotonic()
    if now - _health["at"] < HEALTH_TTL_S:
        return _health["body"]
    body, why = None, "answered"
    try:
        r = httpx.get(f"{voice_service_url()}/healthz", timeout=2)
        data = r.json() if r.status_code == 200 else None
        body = data if isinstance(data, dict) else None
        why = f"HTTP {r.status_code}" if body is None else why
    except (httpx.HTTPError, ValueError) as e:
        why = type(e).__name__
    up = _is_up(body)
    if up != _health["up"] and _health["up"] is not None:
        if up:
            log.info("try: voice service is back, own-stack calls use it again")
        else:
            log.warning("try: voice service unavailable (%s), Vapi takes own-stack calls", why)
    _health.update(at=now, body=body, up=up)
    return body


def own_stack_up() -> bool:
    """The voice service answers `ok: true` and Sarvam isn't failing (issue #86). `failing` clears
    by itself 10 minutes after a failure (the service's `health.FAILING_FOR_S`), so calls come back
    to our stack without a restart."""
    return _is_up(voice_service_health())


def voice(conn: db.Conn, t: db.Row) -> dict | None:
    """What the browser needs to start a web call to this business, or None if it can't.

    `stack` says which voice stack runs the call (`voice_stack`, issue #85).
    - `vapi`: the assistant is the business's own (its row); for the demo clinic only, while its
      row has none, the original one in .env (contracts.md §1.10).
    - `own`: our voice service. The URL and the call token come from `/start`, after the caps.
      While the service is down or Sarvam is failing, calls go to Vapi if this business has it,
      marked `fallback: true` (issue #86). Not set up at all is None, never a quiet fallback."""
    if tenancy.voice_stack(conn) == "own":
        if not own_stack_ready():
            return None
        if own_stack_up():
            return {"stack": "own"}
        backup = _vapi(conn, t)  # logged once when the service went down, not per page
        return backup | {"fallback": True} if backup else None
    return _vapi(conn, t)


def _vapi(conn: db.Conn, t: db.Row) -> dict | None:
    public_key = env("VAPI_PUBLIC_KEY")
    assistant = t["vapi_assistant_id"] or (
        env("VAPI_ASSISTANT_ID") if uses_env_assistant(conn, t) else ""
    )
    if not (public_key and assistant):
        return None
    return {"stack": "vapi", "public_key": public_key, "assistant_id": assistant}


@router.get("/api/try/{public_id}")
def info(public_id: str, conn: db.Conn = Depends(get_public_conn)) -> dict:
    t = tenancy.get(conn, conn.tid)
    s = cs.load(conn)
    return {
        "public_id": t["public_id"],
        "name": s["name"],
        "city": s.get("city", ""),
        "template": t["template"],
        "modules": loader.modules(t["template"]),
        "labels": s.get("labels", {}),
        "voice": voice(conn, t),
        "try_saying": loader.try_saying(t["template"]),
    }


def _cap(name: str, default: int) -> int:
    raw = env(name)
    return int(raw) if raw.isdigit() else default


def _day_bounds() -> tuple[str, str]:
    """Today in IST as [start, end) stamps, comparable with `db.stamp()` text."""
    today = config.now().date()
    return today.isoformat(), (today + timedelta(days=1)).isoformat()


def _calls_today(conn: db.Conn, tenant_id: str | None) -> int:
    start, end = _day_bounds()
    sql = "SELECT COUNT(*) FROM events WHERE type = ? AND created_at >= ? AND created_at < ?"
    params: tuple = (CALL_EVENT, start, end)
    if tenant_id is not None:
        sql += " AND tenant_id = ?"
        params += (tenant_id,)
    return conn.execute(sql, params).fetchone()[0]


@router.post("/api/try/{public_id}/start")
def start(public_id: str, conn: db.Conn = Depends(get_public_conn)) -> dict:
    """The call-cap check before the browser starts a web call (contracts.md §1.10). Counts the call
    when it allows it. There is no Vapi budget, so the caps are what keep the demo minutes in check.
    The call is counted before the check and taken back if refused: checking first would let calls
    started at the same moment all pass.
    On the `own` stack it also returns the voice service URL and a signed call token (§6.3)."""
    t = tenancy.get(conn, conn.tid)
    stack = voice(conn, t)
    if stack is None:
        raise ApiError(
            503, "VOICE_NOT_CONFIGURED", "This business's voice agent isn't switched on yet."
        )
    used_up = ApiError(
        429, "MINUTES_USED_UP", "Today's free demo minutes are used up. Please try again tomorrow."
    )
    per_business = _cap("CALLS_PER_BUSINESS_PER_DAY", CALLS_PER_BUSINESS_PER_DAY)
    overall = _cap("DEMO_CALLS_PER_DAY", DEMO_CALLS_PER_DAY)
    with conn:
        event = conn.execute(
            "INSERT INTO events (tenant_id, type, created_at) VALUES (?, ?, ?) RETURNING id",
            (conn.tid, CALL_EVENT, db.stamp()),
        ).fetchone()
    everyone = db.connect_unchecked()  # the overall cap counts every business's calls
    try:
        allowed = (
            _calls_today(conn, conn.tid) <= per_business and _calls_today(everyone, None) <= overall
        )
    finally:
        everyone.close()
    if not allowed:
        with conn:
            conn.execute(
                "DELETE FROM events WHERE tenant_id = ? AND id = ?", (conn.tid, event["id"])
            )
        raise used_up
    # TODO(V8, #87): a neutral name for this limit; it reads VAPI_MAX_CALL_SECONDS for both stacks.
    max_seconds = vapi.max_call_seconds()
    if stack["stack"] != "own":
        # The assistant too: a page that expected our own stack can still start this Vapi call.
        return {"max_call_seconds": max_seconds} | stack
    token, _ = call_token.issue(conn.tid, t["public_id"], max_seconds)
    return {
        "stack": "own",
        "max_call_seconds": max_seconds,
        "url": voice_service_url(),
        "token": token,
    }


@router.get("/api/try/{public_id}/board")
def board(public_id: str, conn: db.Conn = Depends(get_public_conn)) -> dict:
    """Today's register (bookings) or order board (orders), with masked names and no phones. Polled
    every few seconds during a call, so it reads only today and tomorrow."""
    t = tenancy.get(conn, conn.tid)
    if "bookings" in loader.modules(t["template"]):
        days = masked_days(conn, cs.load(conn), resource_key="resource")
        for d in days:
            d.pop("long", None)
            for col in d["columns"]:
                col["slots"] = [
                    {"time": sl["time"], "state": sl["state"], "booking": sl["booking"]}
                    for sl in col["slots"]
                ]
        return {"kind": "bookings", "days": days}
    if "orders" not in loader.modules(t["template"]):
        raise ApiError(404, "NOT_FOUND", "This business has no public board.")
    today = config.now().date().isoformat()
    return {
        "kind": "orders",
        "orders": [
            {
                "id": o["id"],
                "number": str(o["number"]),
                "shop": mask(o["shop_name"]),
                "items": len(o["items"]),
                "total": o["total"],
                "status": o["status"],
                "source": o["source"],
                "created_at": o["created_at"],
            }
            for o in orders.list_orders(conn, day=today)
        ],
    }
