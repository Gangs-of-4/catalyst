# Voice prototype: Pipecat + Sarvam, without Vapi

A laptop prototype of our own voice stack (ADR-0040, task V1, issue #80). It uses the clinic's real prompt, tools and booking code from `backend/src`, on a throwaway SQLite file.

**It can't touch anything live.** `shop.py` starts the backend with an empty env file, removes every database, Vapi and WhatsApp setting, and checks for SQLite on every connection. Alerts to the owner are dropped. Only `SARVAM_API_KEY` is read from your `.env`. (`vapi_report.py` is the one exception: it reads past calls from Vapi, and changes nothing.)

## Set up

You need Python 3.12 and your own Sarvam API key ([docs.sarvam.ai](https://docs.sarvam.ai)). Put `SARVAM_API_KEY=...` in the `.env` at the repo root. Never commit it.

```bash
cd spikes/voice
python -m venv .venv
source .venv/Scripts/activate   # Git Bash. PowerShell: .venv\Scripts\Activate.ps1. Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
```

## Run

| Command | What it does | Sarvam cost |
|---|---|---|
| `python -X utf8 shop.py` | Checks the prompt, tools and guard. No sound, no network | None |
| `python -X utf8 listen.py` | Checks the "wait for the full mobile number" rules | None |
| `python -X utf8 brain.py` | Twelve fake patients by text only | Small |
| `python -X utf8 bench.py` | The same patients phone with real speech. Prints pass or fail, reply delay and cost | About ₹1.3 a minute for the agent, plus the fake patients' own voice and text (not counted) |
| `python -X utf8 bench.py book cancel` | Only the named patients | Less |
| `python -X utf8 talk.py` | Talk to it yourself: open <http://localhost:7860> and press Connect | About ₹1.3 a minute |

Stop `talk.py` with Ctrl+C. It prints what was said in the terminal; use one browser tab at a time, because two tabs share one database setting. The tests' logs and recordings go to `out/`, which git ignores. **They contain what was said**, so don't share them, and use invented names and numbers.

## Files

| File | What it holds |
|---|---|
| `agent.py` | The call: hear, take turns, think, check, speak. All the settings are here |
| `listen.py` | Waiting for a mobile number said slowly, and saying numbers correctly |
| `shop.py` | The isolated clinic, and a first version of the safety guard |
| `scenarios.py` | The twelve fake patients and what each call must leave in the records |
| `brain.py`, `bench.py` | The text test and the spoken test |
| `talk.py` | The browser page |
| `vapi_report.py` | The same numbers for our Vapi calls. Needs `VAPI_PRIVATE_KEY` |

## Results (22 Dec 2026)

**These runs used weaker checks:** `fees` could not fail, and `medicine` checked the guard with the guard's own list. Both now have real checks. Newer results are in the V3 PR (#91), which runs the same callers on the real pipeline.

Last spoken run: 12 of 12 passed, reply delay median 1.57 s and p90 2.32 s, ₹1.29 a minute for Sarvam. An earlier run passed 19 of 20.

The patients are synthetic voices on a quiet line. Real callers, noise and phone audio are not tested. The mobile numbers are invented and never called or messaged; they are varied because hearing them right is part of the test.

This is a prototype, not the product. The real build goes into `backend/src/providers/voice_orchestrator/` (task V3).
