// Tests for the Worker (ADR-0043). Run from frontend/: node cloudflare/worker.test.mjs
import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import worker, { backendOrigin, isForwarded, tick } from "./worker.js";

const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
});

const assets = { fetch: async (req) => new Response(`asset ${new URL(req.url).pathname}`) };
const env = { ASSETS: assets, BACKEND_URL: "https://backend.example.com/" };

test("only /api/* and /healthz are forwarded", () => {
  assert.equal(isForwarded("/api/me"), true);
  assert.equal(isForwarded("/healthz"), true);
  assert.equal(isForwarded("/desk"), false);
  assert.equal(isForwarded("/apifoo"), false);
});

test("BACKEND_URL must be a bare https origin", () => {
  assert.equal(backendOrigin("https://backend.example.com/"), "https://backend.example.com");
  assert.equal(backendOrigin("http://backend.example.com"), "");
  assert.equal(backendOrigin("https://backend.example.com/api"), "");
  assert.equal(backendOrigin(undefined), "");
});

test("pages are served from the static assets", async () => {
  globalThis.fetch = async () => assert.fail("pages must not reach the backend");
  const res = await worker.fetch(new Request("https://site.example/settings"), env);
  assert.equal(await res.text(), "asset /settings");
});

test("an API call goes to the backend with its method, query, headers and body, and comes back unchanged", async () => {
  let seen;
  globalThis.fetch = async (req) => {
    seen = { url: req.url, method: req.method, csrf: req.headers.get("x-requested-with"), cookie: req.headers.get("cookie"), host: req.headers.get("host"), redirect: req.redirect, body: await req.text() };
    const headers = new Headers({ "Content-Type": "application/json" });
    headers.append("Set-Cookie", "catalyst_session=abc; HttpOnly; Secure; SameSite=Lax; Path=/");
    return new Response('{"ok":true}', { status: 201, headers });
  };
  const req = new Request("https://site.example/api/login?next=%2Fdesk", {
    method: "POST",
    headers: { "X-Requested-With": "catalyst", Cookie: "a=1", Host: "site.example", "Content-Type": "application/json" },
    body: '{"email":"owner@example.com"}',
  });
  const res = await worker.fetch(req, env);
  assert.equal(seen.url, "https://backend.example.com/api/login?next=%2Fdesk");
  assert.equal(seen.method, "POST");
  assert.equal(seen.csrf, "catalyst");
  assert.equal(seen.cookie, "a=1");
  assert.notEqual(seen.host, "site.example");
  assert.equal(seen.redirect, "manual");
  assert.equal(seen.body, '{"email":"owner@example.com"}');
  assert.equal(res.status, 201);
  assert.match(res.headers.get("set-cookie"), /catalyst_session=abc; HttpOnly/);
});

test("a missing backend URL or an unreachable backend gives a JSON error the app can show", async () => {
  let res = await worker.fetch(new Request("https://site.example/healthz"), { ASSETS: assets });
  assert.equal(res.status, 503);
  assert.equal((await res.json()).code, "BACKEND_NOT_CONFIGURED");
  globalThis.fetch = async () => {
    throw new TypeError("network down");
  };
  res = await worker.fetch(new Request("https://site.example/api/me"), env);
  assert.equal(res.status, 502);
  assert.equal((await res.json()).code, "BACKEND_UNREACHABLE");
});

const SECRET = "s".repeat(40);

test("the tick posts to the backend with the shared secret", async () => {
  let seen;
  const fake = async (url, init) => {
    seen = { url, method: init.method, secret: init.headers["X-Tick-Secret"] };
    return new Response("{}", { status: 200 });
  };
  const r = await tick({ BACKEND_URL: "https://backend.example.com/", TICK_SECRET: ` ${SECRET} ` }, fake);
  assert.deepEqual(r, { ok: true, why: "" });
  assert.deepEqual(seen, { url: "https://backend.example.com/api/internal/tick", method: "POST", secret: SECRET });
});

test("no tick without a backend or a long enough secret", async () => {
  const fake = async () => assert.fail("must not call the backend");
  assert.deepEqual(await tick({ BACKEND_URL: "https://backend.example.com", TICK_SECRET: "short" }, fake), {
    ok: false,
    why: "not configured",
  });
  assert.deepEqual(await tick({ BACKEND_URL: "http://backend.example.com", TICK_SECRET: SECRET }, fake), {
    ok: false,
    why: "not configured",
  });
});

test("a refused or unreachable tick is reported, never thrown", async () => {
  const env2 = { BACKEND_URL: "https://backend.example.com", TICK_SECRET: SECRET };
  assert.deepEqual(await tick(env2, async () => new Response("", { status: 401 })), { ok: false, why: "HTTP 401" });
  const down = async () => {
    throw new TypeError("fetch failed");
  };
  assert.deepEqual(await tick(env2, down), { ok: false, why: "TypeError" });
});

test("the cron handler hands the tick to waitUntil and logs a failure", async () => {
  const waited = [];
  const errors = [];
  const realError = console.error;
  console.error = (m) => errors.push(m);
  globalThis.fetch = async () => new Response("", { status: 503 });
  try {
    await worker.scheduled({}, { BACKEND_URL: "https://backend.example.com", TICK_SECRET: SECRET }, {
      waitUntil: (p) => waited.push(p),
    });
    await Promise.all(waited);
  } finally {
    console.error = realError;
  }
  assert.equal(waited.length, 1);
  assert.deepEqual(errors, ["tick failed: HTTP 503"]);
});
