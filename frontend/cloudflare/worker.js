// Cloudflare Worker for the React app (ADR-0043). The app's files are Workers static assets
// (wrangler.jsonc); every page route gets the app shell through the single-page-application fallback.
//
// This script runs only for /api/* and /healthz (`run_worker_first`). It forwards the request to the
// backend (BACKEND_URL, an https origin) and returns the response unchanged, Set-Cookie included, so the
// browser sees one origin and the HttpOnly session cookie stays first-party (ADR-0041). No other logic
// and no storage. Webhooks (Vapi, Twilio) call the backend directly, not through here.
//
// It also holds the backend's clock (ADR-0044): two Cron Triggers (wrangler.jsonc) run `scheduled`
// every 15 minutes in the day and every hour at night, which calls POST /api/internal/tick with the shared TICK_SECRET (a Worker
// secret). The backend on Vercel runs nothing between requests, so this is what runs its reminders,
// repeating alerts and summaries.

const json = (status, detail, code) =>
  new Response(JSON.stringify({ detail, code }), { status, headers: { "Content-Type": "application/json" } });

export const isForwarded = (pathname) => pathname === "/healthz" || pathname.startsWith("/api/");

/** The backend origin from BACKEND_URL, or "" when it's missing or not a bare https origin. */
export function backendOrigin(value) {
  const raw = (value || "").trim().replace(/\/+$/, "");
  return /^https:\/\/[^\s/]+$/.test(raw) ? raw : "";
}

/** The same request, aimed at the backend: method, headers (but Host), body and query kept. */
export function toBackend(request, origin) {
  const url = new URL(request.url);
  const headers = new Headers(request.headers);
  headers.delete("host");
  const hasBody = !["GET", "HEAD"].includes(request.method);
  return new Request(origin + url.pathname + url.search, {
    method: request.method,
    headers,
    body: hasBody ? request.body : undefined,
    redirect: "manual", // a backend redirect goes back to the browser as it is
    ...(hasBody ? { duplex: "half" } : {}),
  });
}

const MIN_SECRET_LENGTH = 32;

/** One tick: ask the backend to run its scheduled jobs. Returns what happened, for the log. */
export async function tick(env, fetchImpl = fetch) {
  const origin = backendOrigin(env.BACKEND_URL);
  const secret = (env.TICK_SECRET || "").trim();
  if (!origin || secret.length < MIN_SECRET_LENGTH) return { ok: false, why: "not configured" };
  try {
    const res = await fetchImpl(origin + "/api/internal/tick", {
      method: "POST",
      headers: { "X-Tick-Secret": secret },
    });
    return { ok: res.ok, why: res.ok ? "" : `HTTP ${res.status}` };
  } catch (err) {
    return { ok: false, why: err && err.name ? err.name : "unreachable" };
  }
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    if (!isForwarded(pathname)) return env.ASSETS.fetch(request);
    const origin = backendOrigin(env.BACKEND_URL);
    if (!origin) return json(503, "The backend isn't configured for this site.", "BACKEND_NOT_CONFIGURED");
    try {
      return await fetch(toBackend(request, origin));
    } catch {
      return json(502, "We couldn't reach the server. Try again in a minute.", "BACKEND_UNREACHABLE");
    }
  },

  // The Cron Trigger. A failed tick is logged (Workers logs) and the backend reports a missed one
  // at the next tick that gets through, so nothing is retried here.
  async scheduled(_controller, env, ctx) {
    ctx.waitUntil(
      tick(env).then((r) => {
        if (!r.ok) console.error(`tick failed: ${r.why}`);
      }),
    );
  },
};
