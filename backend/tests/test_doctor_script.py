"""scripts/doctor.py, the setup check: nothing else in CI runs it."""

import importlib.util
from pathlib import Path

from src import seed
from src.core import tenancy

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "doctor.py"


def test_the_setup_check_runs_to_the_end(conn, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("doctor_script", SCRIPT)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    for name, _, _ in script.VALUES:  # no network: nothing is set up
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(script.sys.stdout, "reconfigure", lambda **_: None, raising=False)
    assert script.main() == 1
    assert "No WhatsApp numbers" in capsys.readouterr().out

    tenancy.update_owner_whatsapp(conn, seed.ensure(conn), "+919000000001")
    script.main()
    assert "1 WhatsApp number(s) can give commands" in capsys.readouterr().out
