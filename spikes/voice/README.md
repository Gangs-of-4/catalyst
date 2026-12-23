# Voice tests: fake callers for our own voice stack

Fourteen fake callers who phone the real voice pipeline (`backend/src/providers/voice_orchestrator/pipecat/`, ADR-0040) and check what ends up in the records. Run them before and after any change to the voice settings, the prompt or the guard, and put both results in the PR. The prototype this folder started as is in PR #89.

**It can't touch anything live.** `shop.py` starts the backend with an empty env file, removes every database, Vapi and WhatsApp setting, and checks for SQLite before every tool. With no WhatsApp settings, no alert can be sent. Only `SARVAM_API_KEY` is read from your `.env`. (`vapi_report.py` is the one exception: it reads past calls from Vapi, and changes nothing.)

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
| `python -X utf8 brain.py` | All fourteen callers by text only | Small |
| `python -X utf8 bench.py` | The same callers phone with real speech. Prints pass or fail, reply delay and cost | About ₹1.3 a minute for the agent, plus the fake callers' own voice and text (not counted) |
| `python -X utf8 bench.py book cancel` | Only the named callers | Less |

To talk to it yourself, run the voice service: see `backend/src/providers/voice_orchestrator/README.md`.

Sarvam's pay-as-you-go limit is 60 model requests a minute. The fake callers use it too, so don't run the text and spoken tests together. Logs and recordings go to `out/`, which git ignores. **They contain what was said**, so don't share them, and use invented names and numbers.

## Files

| File | What it holds |
|---|---|
| `shop.py` | One demo business in its own throwaway database |
| `scenarios.py` | The twelve patients and two shops, and what each call must leave in the records |
| `brain.py`, `bench.py` | The text test and the spoken test |
| `vapi_report.py` | The same numbers for our Vapi calls. Needs `VAPI_PRIVATE_KEY` |

## Results (22 Dec 2026)

Last spoken run: 12 of 12 passed, reply delay median 1.57 s and p90 2.32 s, ₹1.29 a minute for Sarvam. An earlier run passed 19 of 20.

The patients are synthetic voices on a quiet line. Real callers, noise and phone audio are not tested. The mobile numbers are invented and never called or messaged; they are varied because hearing them right is part of the test.
