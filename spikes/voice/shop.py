"""The clinic side of the spike: the real prompt, tools and safety scan from backend/src, on a
throwaway SQLite file. Nothing here can reach the live database, Vapi or WhatsApp: the backend is
given an empty env file, and only SARVAM_API_KEY is read from the real one."""

import os
import re
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
OUT = HERE / "out"
OUT.mkdir(exist_ok=True)

SARVAM_API_KEY = (dotenv_values(REPO / ".env").get("SARVAM_API_KEY") or "").strip()

_work = Path(tempfile.mkdtemp(prefix="catalyst-voice-"))
(_work / "empty.env").write_text("", encoding="utf-8")
for name in list(os.environ):
    if name.startswith(
        ("VAPI_", "TWILIO_", "WHATSAPP_", "META_", "DATABASE_URL", "GROQ_", "DEMO_")
    ):
        del os.environ[name]
os.environ["CATALYST_ENV_FILE"] = str(_work / "empty.env")
os.environ["CATALYST_DB"] = str(_work / "spike.db")
os.environ["SESSION_SECRET"] = "spike-only"
sys.path.insert(0, str(REPO / "backend"))

from src import seed  # noqa: E402
from src.agents import prompt, tools  # noqa: E402
from src.agents.tool_schemas import TOOLS  # noqa: E402
from src.core import db  # noqa: E402
from src.core import settings as cs  # noqa: E402
from src.safety import post_call  # noqa: E402
from src.verticals import loader  # noqa: E402


def only_sqlite() -> None:
    """Not an assert: `python -O` would skip that, and this keeps the tests off the live database."""
    if db.dialect() != "sqlite":
        raise SystemExit("The voice tests must never run on the live database.")


only_sqlite()

SAFE_REPLY = (
    "मैं medical सलाह नहीं दे सकती, यह doctor ही बता पाएँगे। क्या मैं appointment book कर दूँ?"
)
END_CALL = {
    "name": "end_call",
    "description": "End the phone call. Use only after the caller is done and you said goodbye.",
    "parameters": {"type": "object", "properties": {}, "required": []},
}


class Clinic:
    """One demo clinic in its own database file, for one call."""

    def __init__(self, name: str):
        os.environ["CATALYST_DB"] = str(_work / f"{name}.db")
        self.path = os.environ["CATALYST_DB"]
        only_sqlite()
        conn = db.connect()
        self.tid = seed.ensure(conn, with_demo_data=False)
        conn.close()
        self.call_id = f"spike-{name}"
        self.allowed = loader.tool_names("clinic")
        self.schemas = [f for f in TOOLS if f["name"] in self.allowed] + [END_CALL]
        self.log: list[tuple[str, dict, str]] = []
        with self._conn() as conn:
            self.system, self.greeting = prompt.build(conn, cs.load(conn), "clinic")

    def _conn(self):
        import contextlib

        @contextlib.contextmanager
        def scoped():
            os.environ["CATALYST_DB"] = self.path
            # Checked every time: Pipecat's runner loads .env into the process.
            only_sqlite()
            conn = db.connect().for_tenant(self.tid)
            try:
                yield conn
            finally:
                conn.close()

        return scoped()

    def run(self, name: str, args: dict) -> str:
        with self._conn() as conn:
            ctx = tools.Ctx(conn=conn, settings=cs.load(conn), call_id=self.call_id)
            result = tools.run(ctx, name, args, self.allowed)
            conn.commit()
        # ctx.defer (owner alerts) is dropped on purpose: a spike never messages anyone.
        self.log.append((name, args, result))
        return result

    def rows(self, table: str) -> list[dict]:
        assert table in ("bookings", "inbox")
        with self._conn() as conn:
            q = f"SELECT * FROM {table} WHERE tenant_id = ? ORDER BY id"
            return [dict(r) for r in conn.execute(q, (self.tid,)).fetchall()]


_END = re.compile(r"[।?!\n]|\.(?=\s)")


class Guard:
    """Holds the reply until a sentence is complete, checks it, then lets it through. A sentence
    that gives medical advice is replaced, and the rest of that reply is dropped."""

    def __init__(self):
        self.buf, self.blocked, self.hits = "", False, []

    def reset(self):
        self.buf, self.blocked = "", False

    def _check(self, sentence: str) -> str:
        if self.blocked or not sentence:
            return ""
        hit = post_call.scan([sentence])
        if hit:
            self.hits += hit
            self.blocked = True
            return SAFE_REPLY
        return sentence

    def feed(self, text: str) -> str:
        self.buf += text
        out = ""
        while m := _END.search(self.buf):
            sentence, self.buf = self.buf[: m.end()], self.buf[m.end() :]
            out += self._check(sentence)
        return out

    def flush(self) -> str:
        rest, self.buf = self.buf, ""
        return self._check(rest)


if __name__ == "__main__":
    c = Clinic("selftest")
    print("prompt chars", len(c.system), "tools", len(c.schemas), "| greeting:", c.greeting)
    print(c.run("find_slots", {"date": "kal", "time": "shaam 5 baje"}))
    g = Guard()
    print(g.feed("जी। आप paracetamol 500 mg ले लीजिए। ठीक है।") + g.flush(), g.hits)
    print("bookings", c.rows("bookings"))
