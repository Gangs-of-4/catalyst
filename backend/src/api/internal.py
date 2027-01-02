"""Calls from our own infrastructure, not from browsers (ADR-0044).

`POST /api/internal/tick`: the Cloudflare Worker's Cron Trigger calls it every few minutes with the
shared `TICK_SECRET` in `X-Tick-Secret`; it runs the scheduled jobs (`workers/tick.py`). No session
and no CSRF header: the secret is the only key.
"""

import hmac

from fastapi import APIRouter, Header

from ..core import db
from ..core.config import env
from ..workers import tick
from .errors import ApiError

router = APIRouter(prefix="/api/internal")
MIN_SECRET_LENGTH = 32


@router.post("/tick")
def run_tick(x_tick_secret: str = Header(default="")) -> dict:
    secret = env("TICK_SECRET")
    if len(secret) < MIN_SECRET_LENGTH:
        raise ApiError(503, "TICK_NOT_CONFIGURED", "TICK_SECRET isn't set on the backend.")
    if not hmac.compare_digest(x_tick_secret.encode(), secret.encode()):
        raise ApiError(401, "UNAUTHENTICATED", "That isn't the tick secret.")
    conn = db.connect_unchecked()  # the jobs work across businesses
    try:
        return tick.run(conn)
    finally:
        conn.close()
