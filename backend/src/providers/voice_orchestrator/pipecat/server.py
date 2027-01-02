"""The voice service: a second process next to the backend API, for browser calls over WebRTC.

    cd backend && python -m src.providers.voice_orchestrator.pipecat.server

It needs an always-on host (a call is one open connection), so it never runs on Vercel.

A call needs the signed call token that `POST /api/try/{public_id}/start` gives the browser
(contracts.md §6.3, issue #85): the business and the time limit come from the token, never from the
browser, and each token starts one call. `VOICE_LOCAL=1` also lets the local test page name a
business itself, but only on the local SQLite database.

**Run it as one process with one worker.** Used tokens are remembered in this process's memory, so
a second worker, or a restart, could accept a token again within its minute (contracts.md §6.3).
"""

import asyncio
import sys
import time
from pathlib import Path
from typing import Literal

import uvicorn
from aiortc import RTCIceServer
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from loguru import logger
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.request_handler import (
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.runner import WorkerRunner
from pydantic import BaseModel, Field, model_validator

from ....agents.prompt import NoPrompt
from ....agents.voice_call import UnknownBusiness, VoiceCall
from ....core import call_token, db
from ....core.config import env
from ....core.log import log
from . import apology, health
from .pipeline import RATE_IN, RATE_OUT, RunningCall, build

MAX_CALL_SECONDS = 180
MAX_CALLS = (
    5  # Sarvam's pay-as-you-go limit is 60 model requests a minute, about 7 calls (estimate)
)

# Pipecat's own debug and info logs print what was said. Never on a server (CLAUDE.md rule 3).
logger.remove()
logger.add(sys.stderr, level="ERROR", format="{time:HH:mm:ss} {level} {name}:{line}")

app = FastAPI(title="Catalyst voice service", docs_url=None, redoc_url=None, openapi_url=None)


def allowed_origins() -> list[str]:
    """`VOICE_ALLOWED_ORIGINS`, comma-separated: the web app origins that may call /offer."""
    return [o.strip().rstrip("/") for o in env("VOICE_ALLOWED_ORIGINS").split(",") if o.strip()]


def add_cors(target: FastAPI, origins: list[str]) -> None:
    """Let only `origins` call /offer from a browser. None by default."""
    if origins:
        target.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["POST"],
            allow_headers=["Content-Type"],
        )


STUN_URL = "stun:stun.cloudflare.com:3478"


def ice_servers() -> list[RTCIceServer]:
    """How this service learns its public address. A cloud server sees only its private one, and an
    answer with only that connects nobody outside. Off by default for local testing, which doesn't
    need it and where asking can take 5 s (one wait for every network adapter)."""
    url = env("VOICE_STUN_URL", "off" if env("VOICE_LOCAL") == "1" else STUN_URL)
    if url.lower() == "off":
        return []
    if not url.startswith("stun:"):
        raise ValueError("VOICE_STUN_URL must look like stun:host:port, or be off.")
    return [RTCIceServer(urls=url)]


add_cors(app, allowed_origins())
_webrtc = SmallWebRTCRequestHandler(ice_servers=ice_servers())
_calls: set[asyncio.Task] = set()
_connecting = 0  # offers accepted but not yet in `_calls`: they hold a line too
_used: dict[str, int] = {}  # call ids already started, until their token expires: one call each
_credit = "unknown"  # Sarvam credit by our own count, after the last call: ok, low or unknown
_credit_checked = False  # worked out once after a start, so a restart doesn't read "unknown"


class Offer(BaseModel):
    token: str | None = Field(default=None, min_length=1, max_length=4096)
    business: str | None = Field(default=None, min_length=1, max_length=64)  # VOICE_LOCAL only
    sdp: str = Field(min_length=1, max_length=100_000)
    type: Literal["offer"]

    @model_validator(mode="after")
    def _one_of(self):
        if (self.token is None) == (self.business is None):
            raise ValueError("send a call token")
        return self


class Who(BaseModel):
    """Which business a call is for, and how long it may last."""

    public_id: str
    tenant_id: str | None = None  # from the token: the call must be for this business
    call_id: str | None = None
    max_seconds: int
    started: bool = False  # a call task exists: from then on the token stays used, whatever happens


def _who(body: Offer) -> Who:
    """The caller's right to this call. Raises HTTPException."""
    if body.token is None:  # the local test page names its business itself
        if not _local():
            raise HTTPException(403, "A call needs a call token.")
        if db.dialect() != "sqlite":  # a test call must never book in the live clinic
            raise HTTPException(503, "VOICE_LOCAL works only with the local SQLite database.")
        return Who(
            public_id=body.business, max_seconds=_number("VOICE_MAX_CALL_SECONDS", MAX_CALL_SECONDS)
        )
    if not call_token.configured():
        raise HTTPException(503, "VOICE_TOKEN_SECRET is not set.")
    try:
        claims = call_token.verify(body.token)
    except call_token.BadToken:
        raise HTTPException(403, "This call has expired. Please start it again.") from None
    now = int(time.time())
    for used, exp in list(_used.items()):
        if exp <= now:
            del _used[used]
    if claims["call_id"] in _used:
        raise HTTPException(403, "This call has already started. Please start a new one.")
    _used[claims["call_id"]] = claims["exp"]
    return Who(
        public_id=claims["public_id"],
        tenant_id=claims["tid"],
        call_id=claims["call_id"],
        # The service's own cap as well: a mis-issued token can't make a call run on and on.
        max_seconds=min(claims["max_s"], _number("VOICE_MAX_CALL_SECONDS", MAX_CALL_SECONDS)),
    )


def _number(name: str, default: int) -> int:
    raw = env(name)
    return int(raw) if raw.isdigit() else default


def _local() -> bool:
    return env("VOICE_LOCAL") == "1"


@app.get("/healthz")
async def healthz() -> dict:
    """Also read by the backend before a call (issue #86):
    - `sarvam`: `failing` for 10 minutes after a failure, then `ok` again by itself;
    - `credit`: `low` when our count says the prepaid balance is nearly spent (worked out once
      after a restart, then after every call);
    - `apology`: `missing` until the recordings are committed: don't go live without them."""
    global _credit, _credit_checked
    if not _credit_checked:
        _credit_checked = True
        _credit = await asyncio.to_thread(_credit_now)
    return {
        "ok": True,
        "calls": len(_calls),
        "sarvam": health.status(),
        "credit": _credit,
        "apology": "ok" if apology.ready() else "missing",
    }


def _credit_now() -> str:
    try:
        everyone = db.connect_unchecked()
        try:
            return health.check_credit(everyone)
        finally:
            everyone.close()
    except Exception as e:  # the health check must answer even if the database doesn't
        log.error("voice: credit not checked: %s", type(e).__name__)
        return "unknown"


@app.get("/")
async def page():
    if not _local():
        raise HTTPException(404)
    return FileResponse(Path(__file__).with_name("local.html"))


@app.post("/offer")
async def offer(body: Offer) -> dict:
    global _connecting
    who = _who(body)  # marks the token used: a second offer with it is refused from here on
    try:
        key = env("SARVAM_API_KEY")
        if not key:
            raise HTTPException(503, "SARVAM_API_KEY is not set.")
        if len(_calls) + _connecting >= _number("VOICE_MAX_CALLS", MAX_CALLS):
            raise HTTPException(503, "All lines are busy. Please try again in a minute.")
        _connecting += 1  # before the first await, so offers arriving together can't share a line
        try:
            return await _connect(body, who, key)
        finally:
            _connecting -= 1
    except BaseException:
        if who.call_id and not who.started:  # no call started: the token may try again
            _used.pop(who.call_id, None)
        raise


async def _connect(body: Offer, who: Who, key: str) -> dict:
    try:
        call = await asyncio.to_thread(VoiceCall, who.public_id, who.call_id)
    except (UnknownBusiness, NoPrompt):
        raise HTTPException(404, "This business has no voice agent.") from None
    if who.tenant_id is not None and call.tenant_id != who.tenant_id:
        raise HTTPException(403, "This call has expired. Please start it again.")

    async def start(connection: SmallWebRTCConnection) -> None:
        who.started = True  # before anything can fail: the call exists from here on
        task = asyncio.create_task(_run(call, connection, key, who.max_seconds))
        _calls.add(task)
        task.add_done_callback(_calls.discard)

    answer = await _webrtc.handle_web_request(
        SmallWebRTCRequest(sdp=body.sdp, type=body.type), start
    )
    return {"sdp": answer["sdp"], "type": answer["type"]}


async def _save(running: RunningCall) -> None:
    """The call record, for the desk. A call that never connected has none. Tried twice; after that
    the record is lost and only the log says so (V7, #86, alerts the team)."""
    if not running.call.started:
        return
    for attempt in (1, 2):
        if attempt == 2:
            await asyncio.sleep(1)
        try:
            await asyncio.to_thread(
                running.call.finish,
                running.context.messages,
                running.ended_reason or "voice-service-error",
            )
            return
        except Exception as e:
            log.error(
                "voice: call %s not saved, try %d: %s",
                running.call.call_id,
                attempt,
                type(e).__name__,
            )


def _spend(call: VoiceCall, rupees: float) -> None:
    """Count what the call cost, and tell the team if the prepaid credit is running low."""
    global _credit, _credit_checked
    if not call.started:
        return
    try:
        conn = db.connect().for_tenant(call.tenant_id)
        try:
            health.record_spend(conn, call.call_id, rupees)
        finally:
            conn.close()
        everyone = db.connect_unchecked()  # the credit is the team's, across every business
        try:
            _credit = health.check_credit(everyone)
        finally:
            everyone.close()
        _credit_checked = True
    except Exception as e:  # counting must never break the service
        log.error("voice: call %s spend not counted: %s", call.call_id, type(e).__name__)


async def _run(
    call: VoiceCall, connection: SmallWebRTCConnection, key: str, max_seconds: int
) -> None:
    transport = SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(
            audio_in_enabled=True,
            audio_in_sample_rate=RATE_IN,
            audio_out_enabled=True,
            audio_out_sample_rate=RATE_OUT,
        ),
    )
    running = build(call, transport.input(), transport.output(), key)
    limit = asyncio.create_task(running.end_after(max_seconds))

    @transport.event_handler("on_client_connected")
    async def connected(_transport, _client):
        running.connected.set()
        await asyncio.to_thread(call.start)
        await running.greet()

    @transport.event_handler("on_client_disconnected")
    async def disconnected(_transport, _client):
        running.ended("customer-ended-call")
        await running.worker.cancel()

    runner = WorkerRunner(handle_sigint=False)
    try:
        await runner.add_workers(running.worker)
        await runner.run()
    except Exception as e:  # one broken call must not take the service down
        log.error("voice: call %s stopped: %s", call.call_id, type(e).__name__)
    finally:
        limit.cancel()
        await _save(running)
        await asyncio.to_thread(_spend, call, running.usage.cost()["total"])
        log.info(
            "voice: call %s ended after %.1f min, Rs %.2f, %d errors, %d blocked",
            call.call_id,
            running.usage.minutes,
            running.usage.cost()["total"],
            len(running.usage.errors),
            len(call.guard.blocks),
        )


if __name__ == "__main__":
    # 127.0.0.1 unless the host's setup says otherwise (V5, #84): a server sets VOICE_HOST=0.0.0.0.
    host = env("VOICE_HOST") or "127.0.0.1"
    uvicorn.run(app, host=host, port=_number("VOICE_PORT", 7861), log_level="warning")
