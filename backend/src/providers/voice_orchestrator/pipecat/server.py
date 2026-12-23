"""The voice service: a second process next to the backend API, for browser calls over WebRTC.

    cd backend && python -m src.providers.voice_orchestrator.pipecat.server

It needs an always-on host (a call is one open connection), so it never runs on Vercel.

**Local only for now.** Until call tokens exist (task V6, #85) nothing proves which business a browser
may call, so `/offer` answers only when `VOICE_LOCAL=1`, and the service listens on this computer.
"""

import asyncio
import sys
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, HTTPException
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
from pydantic import BaseModel, Field

from ....agents.prompt import NoPrompt
from ....agents.voice_call import UnknownBusiness, VoiceCall
from ....core import db
from ....core.config import env
from ....core.log import log
from .pipeline import RATE_IN, RATE_OUT, RunningCall, build

MAX_CALL_SECONDS = 180
MAX_CALLS = (
    5  # Sarvam's pay-as-you-go limit is 60 model requests a minute, about 7 calls (estimate)
)

# Pipecat's own debug and info logs print what was said. Never on a server (CLAUDE.md rule 3).
logger.remove()
logger.add(sys.stderr, level="ERROR", format="{time:HH:mm:ss} {level} {name}:{line}")

app = FastAPI(title="Catalyst voice service", docs_url=None, redoc_url=None, openapi_url=None)
_webrtc = SmallWebRTCRequestHandler()
_calls: set[asyncio.Task] = set()
_connecting = 0  # offers accepted but not yet in `_calls`: they hold a line too


class Offer(BaseModel):
    business: str = Field(min_length=1, max_length=64)  # public_id
    sdp: str = Field(min_length=1, max_length=100_000)
    type: Literal["offer"]


def _number(name: str, default: int) -> int:
    raw = env(name)
    return int(raw) if raw.isdigit() else default


def _local() -> bool:
    return env("VOICE_LOCAL") == "1"


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True, "calls": len(_calls)}


@app.get("/")
async def page():
    if not _local():
        raise HTTPException(404)
    return FileResponse(Path(__file__).with_name("local.html"))


@app.post("/offer")
async def offer(body: Offer) -> dict:
    global _connecting
    if not _local():
        raise HTTPException(403, "Calls need a call token, which isn't built yet.")
    if db.dialect() != "sqlite":  # a test call must never book in the live clinic
        raise HTTPException(503, "VOICE_LOCAL works only with the local SQLite database.")
    key = env("SARVAM_API_KEY")
    if not key:
        raise HTTPException(503, "SARVAM_API_KEY is not set.")
    if len(_calls) + _connecting >= _number("VOICE_MAX_CALLS", MAX_CALLS):
        raise HTTPException(503, "All lines are busy. Please try again in a minute.")
    _connecting += 1  # before the first await, so offers arriving together can't share a line
    try:
        return await _connect(body, key)
    finally:
        _connecting -= 1


async def _connect(body: Offer, key: str) -> dict:
    # TODO(V6, #85): the business must come from the signed call token, not from the browser, and
    # the call limit from the same token.
    try:
        call = await asyncio.to_thread(VoiceCall, body.business)
    except (UnknownBusiness, NoPrompt):
        raise HTTPException(404, "This business has no voice agent.") from None

    async def start(connection: SmallWebRTCConnection) -> None:
        task = asyncio.create_task(_run(call, connection, key))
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


async def _run(call: VoiceCall, connection: SmallWebRTCConnection, key: str) -> None:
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
    limit = asyncio.create_task(
        running.end_after(_number("VOICE_MAX_CALL_SECONDS", MAX_CALL_SECONDS))
    )

    @transport.event_handler("on_client_connected")
    async def connected(_transport, _client):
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
        log.info(
            "voice: call %s ended after %.1f min, Rs %.2f, %d errors, %d blocked",
            call.call_id,
            running.usage.minutes,
            running.usage.cost()["total"],
            len(running.usage.errors),
            len(call.guard.blocks),
        )


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=_number("VOICE_PORT", 7861), log_level="warning")
