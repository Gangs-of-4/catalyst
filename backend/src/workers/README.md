# `backend/src/workers/`

**Purpose.** Scheduled and background jobs: reminders, weekly summary, repeating urgent alerts, ops health checks.

**Capabilities served.** C6 (alert repeats), C9, C10 (summary), C11 (ops alerts)

**Contracts used.** `contracts.md` §5 (alert and summary formats)

**How jobs run (ADR-0044, Proposed).** A Cloudflare Worker Cron Trigger calls `POST /api/internal/tick` with `TICK_SECRET` (every 15 minutes in the day, hourly at night, to stay within Neon's free compute) (`api/internal.py`), which runs every job registered in `tick.py`'s `JOBS`. A job is a plain function of an unchecked connection that works across businesses, is safe to run twice, and logs IDs only. A failing job is rolled back and never stops the others, and a late tick is logged as missed. Keep jobs light: each tick wakes the database.

**Must not.** Place outbound calls or send SMS (Post-MVP, DLT-gated). Hold state in memory between ticks: each tick may run on a fresh serverless instance.
