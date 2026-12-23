"""The same numbers for the calls already made on Vapi, read from Vapi's own API. Prints figures
only: no transcript, name or number. Usage: vapi_report.py [₹ per $]"""

import sys
from datetime import datetime
from pathlib import Path

import httpx
from dotenv import dotenv_values

env = dotenv_values(Path(__file__).resolve().parents[2] / ".env")
if not env.get("VAPI_PRIVATE_KEY"):
    sys.exit("VAPI_PRIVATE_KEY is not set in .env.")
rate = float(sys.argv[1]) if len(sys.argv) > 1 else 90.0  # VERIFY the day's exchange rate
r = httpx.get(
    "https://api.vapi.ai/call?limit=100",
    headers={"Authorization": f"Bearer {env['VAPI_PRIVATE_KEY']}"},
    timeout=30,
)
r.raise_for_status()
ts = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
turns, mins, usd, fee = [], 0.0, 0.0, 0.0
for c in r.json():
    if not (c.get("startedAt") and c.get("endedAt") and c.get("cost")):
        continue
    m = (ts(c["endedAt"]) - ts(c["startedAt"])).total_seconds() / 60
    if m <= 0:
        continue
    p = (c.get("artifact") or {}).get("performanceMetrics") or {}
    lat = [t["turnLatency"] / 1000 for t in p.get("turnLatencies") or [] if t.get("turnLatency")]
    turns += lat
    mins, usd, fee = mins + m, usd + c["cost"], fee + (c.get("costBreakdown") or {}).get("vapi", 0)
    print(
        f"{c['createdAt'][:10]}  {m:.1f} min  Rs {c['cost'] * rate / m:.2f}/min  turns {len(lat)}  reply average {p.get('turnLatencyAverage', 0) / 1000:.2f}s  worst {max(lat, default=0):.2f}s"
    )
turns.sort()
if mins:
    print(
        f"\nVapi: Rs {usd * rate / mins:.2f}/min over {mins:.1f} min (Vapi's own fee is Rs {fee * rate / mins:.2f} of it)"
    )
if turns:
    print(
        f"reply median {turns[len(turns) // 2]:.2f}s, p90 {turns[int(len(turns) * .9)]:.2f}s, worst {turns[-1]:.2f}s over {len(turns)} turns"
    )
