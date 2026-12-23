"""The business side of the voice tests: the real backend on a throwaway SQLite file. Nothing here
can reach the live database, Vapi or WhatsApp: the backend is given an empty env file, and only
SARVAM_API_KEY is read from the real one."""

import os
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
OUT = HERE / "out"
OUT.mkdir(exist_ok=True)

SARVAM_API_KEY = (
    os.environ.get("SARVAM_API_KEY") or dotenv_values(REPO / ".env").get("SARVAM_API_KEY") or ""
).strip()

_work = Path(tempfile.mkdtemp(prefix="catalyst-voice-"))
(_work / "empty.env").write_text("", encoding="utf-8")
for _name in list(os.environ):
    if _name.startswith(
        ("VAPI_", "TWILIO_", "WHATSAPP_", "META_", "DATABASE_URL", "GROQ_", "DEMO_")
    ):
        del os.environ[_name]
os.environ["CATALYST_ENV_FILE"] = str(_work / "empty.env")
os.environ["CATALYST_DB"] = str(_work / "start.db")
os.environ["SESSION_SECRET"] = "voice-tests-only"
sys.path.insert(0, str(REPO / "backend"))

from src import seed  # noqa: E402
from src.agents.voice_call import VoiceCall  # noqa: E402
from src.core import db  # noqa: E402
from src.orders import catalog  # noqa: E402


def _only_sqlite() -> None:
    """Not an assert: `python -O` would skip that, and this keeps the tests off the live database."""
    if db.dialect() != "sqlite":
        raise SystemExit("The voice tests must never run on the live database.")


class Shop(VoiceCall):
    """One demo business in its own database file, for one call."""

    def __init__(self, name: str, template: str = "clinic"):
        self._path = str(_work / f"{name}.db")
        os.environ["CATALYST_DB"] = self._path
        _only_sqlite()
        conn = db.connect()
        seed.ensure(conn, with_demo_data=False)
        products = REPO / "verticals" / "wholesale" / "sample-catalog.csv"
        shop = conn.for_tenant(seed.demo_ids(conn)["wholesale"])
        catalog.import_csv(shop, products.read_text(encoding="utf-8"))
        conn.close()
        super().__init__(f"demo-{template}", call_id=f"test-{name}")
        self.log: list[tuple[str, dict, str]] = []

    def run_tool(self, tool_call_id: str, name: str, args: dict) -> str:
        os.environ["CATALYST_DB"] = self._path
        _only_sqlite()
        result = super().run_tool(tool_call_id, name, args)
        self.log.append((name, args, result))
        return result

    def rows(self, table: str) -> list[dict]:
        assert table in ("bookings", "inbox", "orders")
        with self._conn() as conn:
            q = f"SELECT * FROM {table} WHERE tenant_id = ? ORDER BY id"
            return [dict(r) for r in conn.execute(q, (self.tenant_id,)).fetchall()]


if __name__ == "__main__":
    for _template in ("clinic", "wholesale"):
        c = Shop(f"selftest-{_template}", _template)
        print(_template, "| prompt chars", len(c.system), "| tools", len(c.schemas))
        print("  ", c.greeting)
    c = Shop("selftest-tools")
    print(c.run_tool("t1", "find_slots", {"date": "kal", "time": "shaam 5 baje"}))
    c.guard.start_reply()
    print(c.guard.feed("जी। आप paracetamol 500 mg ले लीजिए। ठीक है।") + c.guard.finish())
