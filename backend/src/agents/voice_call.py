"""One call on our own voice stack, seen from the brain's side: which business, what the agent knows,
running its tools, and the safety guard. No vendor code (ADR-0032): the voice layer in
`providers/voice_orchestrator/` hears and speaks, and asks this class for everything else.

Every method that touches the database opens its own short connection and blocks, so the voice layer
calls them in a worker thread."""

import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from ..core import db, tenancy
from ..core import settings as cs
from ..core.log import log
from ..safety.guard import TOOL_FOR, Guard
from ..verticals import loader
from . import calls, prompt, tools
from .tool_schemas import TOOLS

END_CALL = {
    "name": "end_call",
    "description": "End the phone call. Use only after the caller is done and you said goodbye.",
    "parameters": {"type": "object", "properties": {}, "required": []},
}


# Owner alerts are sent here, so a slow WhatsApp never holds up the caller. Its threads finish what
# they started even if the call, or the service, is ending.
_alerts = ThreadPoolExecutor(max_workers=4, thread_name_prefix="voice-alert")

TOOL_WAIT_S = 10  # how long a finished call waits for a tool before it is saved
CORRECTION_MARK = "[System check, not the caller."


def _send(job: Callable[[], None]) -> None:
    try:
        job()
    except Exception as e:  # no message text: it can carry caller details
        log.error("voice: an alert failed: %s", type(e).__name__)


# Sarvam sometimes returns a reply with neither words nor a tool (seen once in 14 test calls).
EMPTY_REPLY = (
    "[System check, not the caller. Your last reply was empty and the caller heard nothing."
    " Answer the caller now, or call the tool you meant to call.]"
)
SAY_AGAIN = "माफ़ कीजिए, ज़रा एक बार फिर से बोलिए।"


class UnknownBusiness(LookupError):
    """No business has that public id."""


class VoiceCall:
    def __init__(self, public_id: str, call_id: str | None = None, caller_phone: str | None = None):
        """Raises `UnknownBusiness`, or `prompt.NoPrompt` when its template has no voice agent."""
        self.call_id = call_id or f"own-{uuid.uuid4()}"
        self.caller_phone = caller_phone
        conn = db.connect()
        try:
            t = tenancy.by_public_id(conn, public_id)
            if t is None:
                raise UnknownBusiness(public_id)
            self.tenant_id, self.template = t["id"], t["template"]
            conn = conn.for_tenant(self.tenant_id)
            s = cs.load(conn)
            self.system, self.greeting = prompt.build(conn, s, self.template)
            catalogue, selling = calls.catalogue_terms(conn)
        finally:
            conn.close()
        self.voice = s.get("voice") if s.get("voice") in ("female", "male") else "female"
        self.allowed = loader.tool_names(self.template)
        self.schemas = [f for f in TOOLS if f["name"] in self.allowed] + [END_CALL]
        self.guard = Guard(
            voice=self.voice,
            approved=[s.get("emergency_instruction", "")],
            catalogue=catalogue,
            selling=selling,
        )
        self._advice_reported = False
        self.started = False
        self._tools_running, self._tool_ended = 0, threading.Condition()

    def start(self) -> None:
        """Record that the call began. If that fails the call goes on: `finish` makes the row too."""
        self.started = True
        try:
            with self._conn() as conn:
                calls.touch(conn, self.call_id)
        except Exception as e:
            log.error("voice: call %s start not saved: %s", self.call_id, type(e).__name__)

    def finish(self, messages: list, ended_reason: str) -> str:
        """Save the finished call from the conversation the model saw. What the guard blocked was never
        spoken, so it isn't in there. Returns the outcome.

        A tool can still be running when the caller hangs up (an emergency, say). It is waited for, or
        the record would miss what it did."""
        with self._tool_ended:
            if not self._tool_ended.wait_for(lambda: not self._tools_running, TOOL_WAIT_S):
                log.error("voice: call %s saved with a tool still running", self.call_id)
        lines = []
        for m in messages:
            text = m.get("content") if isinstance(m, dict) else None
            if not isinstance(text, str) or not text.strip() or text.startswith(CORRECTION_MARK):
                continue
            if m.get("role") in ("assistant", "user"):
                lines.append((m["role"], " ".join(text.split())))
        who = {"assistant": "AI", "user": "User"}
        report = calls.Report(
            transcript="\n".join(f"{who[role]}: {text}" for role, text in lines),
            assistant_lines=[text for role, text in lines if role == "assistant"],
            user_spoke=any(role == "user" for role, _ in lines),
            ended_reason=ended_reason,
        )
        with self._conn() as conn:
            return calls.finish(conn, self.call_id, report)

    @contextmanager
    def _conn(self) -> Iterator[db.Conn]:
        conn = db.connect().for_tenant(self.tenant_id)
        try:
            yield conn
        finally:
            conn.close()

    def run_tool(self, tool_call_id: str, name: str, args: dict) -> str:
        """Run one tool for the model and tell the guard what really happened."""
        with self._tool_ended:
            self._tools_running += 1
        try:
            return self._run_tool(tool_call_id, name, args)
        finally:
            with self._tool_ended:
                self._tools_running -= 1
                self._tool_ended.notify_all()

    def _run_tool(self, tool_call_id: str, name: str, args: dict) -> str:
        urgent: list[Callable[[], None]] = []
        try:
            result = self._run_once(tool_call_id, name, args, urgent)
        finally:
            # Even if saving the result failed: the inbox row is already there, and without this an
            # emergency reaches nobody.
            for job in urgent:
                _alerts.submit(_send, job)
        self.guard.tool_result(name, result)
        log.info("voice: call %s tool %s", self.call_id, name)
        return result

    def _run_once(self, tool_call_id: str, name: str, args: dict, urgent: list) -> str:
        with self._conn() as conn:
            ctx = tools.Ctx(
                conn=conn,
                settings=cs.load(conn),
                call_id=self.call_id,
                caller_phone=self.caller_phone,
                defer=urgent,
            )
            return tools.run_once(ctx, tool_call_id, name, args, self.allowed)

    # What to do after the guard stopped a sentence (contracts.md §2).

    def report_advice(self) -> None:
        """The model tried to give medical advice: tell a human, once per call."""
        if self._advice_reported or "escalate" not in self.allowed:
            return
        self._advice_reported = True
        self.run_tool(
            f"{self.call_id}:advice",
            "escalate",
            {
                "category": "grey_zone",
                "summary": "The caller asked for medical advice. The agent did not give any. Please call back.",
            },
        )

    def request_callback(self, claim: str) -> bool:
        """The model twice said something was done that wasn't: a person must finish it."""
        result = self.run_tool(
            f"{self.call_id}:not-done:{claim}",
            "create_callback",
            {
                "reason": "failover",
                "urgent": True,
                "note": f"The agent could not complete this on the call: {claim}. Please call back.",
            },
        )
        return result.startswith("Callback logged")

    @staticmethod
    def correction(claim: str) -> str:
        """What the model is told after a false confirmation, or after a sentence the guard couldn't
        check (`claim` is then not a kind of claim). It has no digits, so it can't be mistaken for
        part of a caller's number."""
        if claim not in TOOL_FOR:
            return (
                f"{CORRECTION_MARK} Your last reply could not be checked, so the caller"
                " did not hear it. Say it again in simpler words.]"
            )
        return (
            f"{CORRECTION_MARK} You said something was done ({claim}), but no tool has "
            f"done it in this call. The caller did not hear it. If you have every detail and the caller "
            f"agreed, call {TOOL_FOR[claim]} now. If a detail is missing, ask for it. Never say it is "
            "done before the tool says so.]"
        )
