# Frontend: Try-it page, receptionist desk, clinic settings

Every page is the **Vite + React + TypeScript + Tailwind + shadcn/ui** app in `app/` (ADR-0042, Phase 2 M8). The old static HTML pages (ADR-0035's demo build) were removed once each had a React version; the backend serves no HTML. Rules for the app are in `context/coding-rules.md` (Frontend).

**Hosting (ADR-0036):** `build.mjs` builds the app and `.github/workflows/deploy-frontend.yml` deploys it to Vercel after CI passes on every push to `main`. Vercel rewrites `/api` and `/healthz` to the backend (ADR-0041). See [Deploying to Vercel](#deploying-to-vercel).

**Rules.** Pages hold no business rules and never touch the database. They call the backend API only, and don't keep patient data in browser storage. Public pages show first names and an initial only, never phone numbers.

## React app (`app/`, ADR-0042)

The frontend: **Vite + React + TypeScript + Tailwind + shadcn/ui**, one page per route below.

**Run it locally** (needs Node 24 LTS; 20.19+ works):

```
cd frontend/app
npm ci
npm run dev          # http://localhost:5173
```

Start the backend too (`uvicorn` on port 8000, see the repo README). The dev server forwards `/api`, `/vapi` and `/healthz` to it, so the login cookie works as same-origin. To use another backend, set `CATALYST_BACKEND_URL`.

| Command | What it does |
|---|---|
| `npm run dev` | Dev server with hot reload |
| `npm run lint` / `npm run typecheck` | ESLint / TypeScript strict (CI runs both) |
| `npm test` | Vitest unit tests (CI) |
| `npm run check:contrast` | WCAG AA check of the colour tokens in `src/index.css` (CI) |
| `npm run build` | Production build into `app/dist/` |

**Layout:**
- `src/index.css`: the design tokens (CSS variables → Tailwind).
- `src/components/ui/`: shadcn-style primitives.
- `src/components/`: shared Catalyst pieces (Field, OfflineBanner, EmptyState, AppHeader).
- `src/lib/api.ts`: the only way to call the backend. It uses relative `/api` paths, adds the CSRF header and turns errors into plain sentences.
- `src/pages/`: one file per route.

**Pages so far:**

| Route | File | What |
|---|---|---|
| `/` | `src/pages/landing.tsx`, `src/components/feature-card.tsx` | Public landing page, mobile first: what Catalyst does, how it works, who it's for, the safety rules, and links to sign up, log in and try a demo call. On phones the main action stays in a bar pinned to the bottom. Needs no backend, so no `WakeGate`. |
| `/admin` | `src/pages/admin.tsx`, `src/features/admin/` | The team's admin page (contracts.md §6.1–6.2). **Dashboard** (default tab, issue #56; `GET /api/admin/overview?scope=real|demo|all`, `GET /api/admin/businesses/{id}`): headline tiles (businesses and active this week, people, calls and call minutes, time in the app, bookings and orders, made by the AI, WhatsApp, feedback), a 28-day single-measure bar chart with tap/hover readout and a table view, "What they used" and "Who made the bookings and orders" bars, and a page per business with its people as counts only. Until the backend has those endpoints (404) it shows what it can from the usage list and says so. Its own password login (`POST /api/admin/login`, the `catalyst_admin` cookie; a 401 anywhere shows the login again; `429 LOCKED` shown as worded). **Usage**: totals across real businesses (demos left out), then each business with logins, last active, all-time bookings/orders, calls and WhatsApp commands, a 4-week table, and its counts-only usage CSV. **Feedback**: Undecided first (or All), each with type, decision and details, a Decide sheet (decision, reason required for Won't do, shipped on, https evidence link, their reaction; `PUT /api/admin/feedback/{id}`) and the Sheet-matching feedback CSV. No admin logout endpoint yet: the session ends after 12 hours or when `ADMIN_PASSWORD` changes |
| `/b/:publicId/try` | `src/pages/try.tsx`, `src/features/try/` | Public test page for one business: talk to its front desk (after the `POST /api/try/{id}/start` cap check: a Vapi web call, or, for a business on our own voice stack, a WebRTC call to our voice service with the call token from `/start`; `src/lib/voice.ts`, ADR-0040) and watch its register or order board update. Covers voice-not-switched-on, minutes-used-up and microphone-blocked states. Endpoint shapes: issue #24 |
| `/demo/:template` | `src/pages/try.tsx` | Opens the demo business's test page (`/b/demo-<template>/try`) |
| `/login` | `src/pages/login.tsx` | Owner login (`POST /api/login`). Already logged in → straight on. Honors a same-app `?next=` path |
| `/desk` | `src/pages/desk.tsx`, `src/features/desk/` | The receptionist's desk for a business that keeps a schedule (`GET /api/desk/day`, `POST /api/desk/bookings`, `POST /api/desk/bookings/{id}/status`, `/api/inbox`, `/api/calls`, `/api/stats`). **Phones:** one doctor per tab, earlier empty times folded away, an urgent-inbox banner, inbox and calls below. **Wide screens:** doctors side by side, inbox and calls on the right. Walk-ins open a bottom sheet; a taken slot offers the free times nearby as one-tap choices and keeps what was typed. Cancel asks first. Refreshes every 5 s, paused while a form is open. A business without the bookings module (the register answers `404`) gets the **order board** instead: orders as cards, newest first, with Open/New/Confirmed/Dispatched/Done filters and today's counts. Each card has one button for the next status, and Cancel sits in its menu and asks first. The add-order form (shop, phone, type-ahead products with qty, a running total, and an idempotency key so a resend never doubles an order) is in the right column on wide screens. On phones it opens from a pinned "New order" button, and closing it keeps the draft. `DUPLICATE_ORDER` points to the open order with "Save as a new order". `TRY_AGAIN` saves again once by itself. The counts strip and filter counts cover the orders loaded so far (the newest 50, plus any older pages opened); an exact count across all orders would need a backend count or `?status=` call later. `/api/orders`, `/api/orders/{id}/status` and `/api/catalog` (code in `src/features/orders/`). |
| `/home` | `src/pages/home.tsx` | The owner's signed-in home (`GET /api/me`), with Log out. An "Edit" button opens the account dialog to change user display name and update password (`PATCH /api/me`, requiring current password). Links to the test page, desk, and settings. |
| `/settings` | `src/pages/settings.tsx`, `src/features/settings/` | The owner's settings (`GET/PUT /api/settings`), one page: Business, Hours (sessions, closed days, appointment length), Doctors and services (clinic) or Orders terms (wholesale), Emergencies (instruction, red-flag words; clinic), Questions and answers, WhatsApp numbers and voice. Section chips at the top; a Save bar pinned to the bottom appears once something changed (Discard puts it back). One save re-syncs only this business's assistant and shows its plain sentence. Errors land on their fields and in a banner; what was typed is kept. Leaving with unsaved changes asks first. **Primary owner WhatsApp** displays the verified owner number and provides a "Change number" dialog (`POST /api/settings/owner-whatsapp`) requiring account password verification. **Assistant persona and greeting** configures custom assistant name and welcome greeting in the voice section. **Leave and holidays** (clinic; `POST/DELETE /api/settings/blocks`) and **Your own instructions** ("Agent ko aur kya batana hai?", `GET/PUT /api/instructions`, `POST /api/instructions/undo`: live count to 500, lines that were not saved listed with the reason, Undo) save on their own, outside the Save bar. **Catalogue** (orders template; `/api/catalog`, `?all=true`, `POST`, `PUT /{id}`, `POST /import`): search, add and change products (rate typed in rupees), mark out of stock, hide and show again, and CSV upload (the file as the raw `text/csv` body, at most 1 MB, checked before sending) with added/updated counts and every skipped row by spreadsheet row number, plus a Download sample link. Every catalogue change saves straight away. |
| `/signup` | `src/pages/signup.tsx`, `src/features/signup/` | Self-serve onboarding: account + business in one step (`GET /api/templates`, `POST /api/signup`), **one step per screen** (1/3 You, 2/3 Your business, 3/3 the template section + optional + consent) with Back/Next in a bar pinned to the bottom on phones. Next checks only that step; the step is in the URL (`?step=2`) so the phone's back button goes to the previous step. The template section is picked by the template's `modules`. A success screen shows the voice agent's state. |
| `/styleguide` | `src/pages/styleguide.tsx` | Every token and component, for review. **Local only** (`npm run dev`): it isn't part of the live site |

**Time in the app** (`src/hooks/use-activity-ping.ts`, issue #56): `/home`, `/desk` and `/settings` send `POST /api/activity` (no body) once a minute, only while the tab is visible and the person tapped, typed or scrolled that minute. It stops for the visit on 401/403/404/405, so it's silent until the backend ships the endpoint.

**Send feedback** (`src/features/feedback/feedback-button.tsx`): a "Feedback" button in the header of `/home` and `/desk` opens a sheet: what it's about (the five §3.1 types in plain words), the message (3 to 2,000 characters, with a count), name (prefilled) and role. `POST /api/feedback`; it lands in the team's log on `/admin`. What was typed survives closing the sheet until it's sent.

**Failure states** (phase2-plan §5 cold starts, §6):
- Pages that need the backend (`/signup`, `/login`, `/home`, `/desk`, `/settings`, `/b/:publicId/try`) sit behind `WakeGate`, wired in `src/App.tsx`. It pings `/healthz` and shows a "waking up" screen while the free backend host wakes.
- `ConnectionBanner` appears when an API call can't reach the backend mid-session, and retries with backoff. When it reconnects it fires a `catalyst:reconnected` window event that pages can listen for.
- The test page checks `/healthz` again before each call ("Waking up the desk… (up to a minute)") if it hasn't seen the backend lately.
- Forms keep what the owner typed through all of this; nothing is cleared on a failed request.

**Design:** `frontend/DESIGN.md` is the source of truth. `/styleguide` (local `npm run dev` only) shows every token and component. Check new work there at 360px and desktop width.

**Adding a page:**
1. Add the route in `src/App.tsx`.
2. Add a rewrite for its path to `/app` in `frontend/vercel.json`. Use `/app`, not `/app.html`: with `cleanUrls` on, Vercel serves the shell at `/app`, and a rewrite to `/app.html` returns 404.

**Deploy:** `build.mjs` builds the app, and puts its shell at `dist/app.html` and its files in `dist/assets/`. `vercel.json` rewrites React routes (now: `/`, `/admin`, `/b/:publicId/try`, `/demo/:template`, `/desk`, `/home`, `/login`, `/settings`, `/signup`) to `/app`, where Vercel serves `dist/app.html` because `cleanUrls` is on.

**Rules:** see `context/coding-rules.md` (Frontend).
- Never put patient or customer data in browser storage.
- Never call the backend by absolute URL.
- Never log personal data (ESLint blocks `console.log`).

## Deploying to Vercel

Production deploys come only from GitHub Actions (`.github/workflows/deploy-frontend.yml`); Vercel's Git integration is off (`vercel.json`). The workflow runs `vercel pull`, `vercel build --prod` and `vercel deploy --prebuilt --prod`. Because the repo is public, Vercel Hobby deploys a merge by any teammate (its commit-author check applies only to private org repos). **Keep the repo public**; see ADR-0036. GitHub records the deployed SHA under the `production` environment.

- **Backend rewrites (ADR-0041).** `vercel.json` can't read environment variables, so between `vercel pull` and `vercel build` the workflow runs `node frontend/configure-vercel.mjs`.
  - It reads `NEXT_PUBLIC_API_URL` from the pulled `.vercel/.env.production.local` and adds rewrites of `/api/*` and `/healthz` to that backend.
  - The browser then talks to one origin, so the HttpOnly session cookie is first-party and no CORS is needed.
  - Webhooks (Vapi, Twilio) still call the backend directly. There are no Vercel functions or middleware: the rewrite only forwards.
- `NEXT_PUBLIC_API_URL` is the backend's public **https origin with no path** (e.g. `https://<backend>.onrender.com`), set in the Vercel project's **Production** environment variables.
  - Empty means no backend rewrites, so the deployed pages show the backend as unreachable.
  - The script refuses anything that isn't an https origin.
- `vercel.json` runs `node build.mjs`, which builds the app.
- Login through the rewrite keeps the session cookie (checked on the live site on 2026-11-12, ADR-0041). The rewrite's timeout on a slow Render response is still VERIFY (issue #53).
- Logged-in pages (`/home`, `/desk`, `/settings`) use the session cookie, which reaches the backend first-party through the `/api` rewrite (ADR-0041). Basic auth is gone (#28).

One-time setup: Vercel project with Root Directory `frontend` and no Git connection; repo secrets `VERCEL_TOKEN`, `VERCEL_ORG_ID`, `VERCEL_PROJECT_ID`.

## Cloudflare Workers (ADR-0043, moving from Vercel)

- `wrangler.jsonc`: the built app (`app/dist`) is served as static assets; every page route gets the app shell (`not_found_handling: single-page-application`).
- `cloudflare/worker.js` runs only for `/api/*` and `/healthz`. It forwards the request to `BACKEND_URL` and returns the response unchanged, `Set-Cookie` included, so the session cookie stays first-party (ADR-0041). Tests: `node cloudflare/worker.test.mjs` from `frontend/` (CI runs them).
- Deploy: `.github/workflows/deploy-cloudflare.yml`, after CI passes on `main`. Secrets `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`, and the repo **variable** `BACKEND_URL` (the backend's https origin, not a secret).
- Site: https://catalyst.catalystfounders.workers.dev. Vercel keeps deploying until this site passes the ADR-0043 checks; then a separate PR removes `vercel.json`, `configure-vercel.mjs`, `build.mjs`, the Vercel workflow and its secrets.
