import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { BookingsBoard, OrdersBoard, TryInfo } from "@/features/try/api";
import { type CallEvents, MicBlockedError } from "@/lib/voice";

import { resetHealth } from "@/lib/health";

import { DemoRedirect, TryPage } from "./try";

const startCallMock = vi.fn();
const startOwnMock = vi.fn();
const micMock = vi.fn();
const loadMock = vi.fn();
vi.mock("@/lib/voice", async () => {
  const actual = await vi.importActual<typeof import("@/lib/voice")>("@/lib/voice");
  return {
    ...actual,
    requestMicrophone: async (...args: unknown[]) => {
      const result = await micMock(...args);
      if (result instanceof Error) throw result;
    },
    loadVoice: async (...args: unknown[]) => {
      const result = await loadMock(...args);
      if (result instanceof Error) throw result;
    },
    // If the spy returns an Error, throw it here, outside the spy, as the real startCall would.
    startCall: async (...args: unknown[]) => {
      const result = await startCallMock(...args);
      if (result instanceof Error) throw result;
      return result;
    },
    startOwnCall: async (...args: unknown[]) => {
      const result = await startOwnMock(...args);
      if (result instanceof Error) throw result;
      return result;
    },
  };
});

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const INFO: TryInfo = {
  public_id: "abc123",
  name: "Example Dental",
  city: "Pune",
  template: "clinic",
  modules: ["bookings"],
  labels: { resource: "Doctor", booking: "Appointment", tenant: "Clinic" },
  voice: { public_key: "pk_test", assistant_id: "asst_test" },
  try_saying: ["Kal subah appointment chahiye", "Sunday ko khula hai?"],
};

function bookings(extra: { time: string; id: number; name: string }[] = []): BookingsBoard {
  const slots = [
    { time: "10:00", state: "booked" as const, booking: { id: 1, name: "Ramesh G.", source: "phone" as const } },
    { time: "10:15", state: "free" as const, booking: null },
    ...extra.map((e) => ({
      time: e.time,
      state: "booked" as const,
      booking: { id: e.id, name: e.name, source: "phone" as const },
    })),
  ];
  return {
    kind: "bookings",
    days: [{ date: "2026-11-11", label: "Today", short: "Wed, 11 Nov", closed: false, columns: [{ resource: "Doctor A", slots }] }],
  };
}

type Handler = (init?: RequestInit) => Response;

function mockApi(routes: Record<string, Handler | Handler[]>) {
  const calls: Record<string, number> = {};
  const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    const key = `${init?.method ?? "GET"} ${String(input)}`;
    const route = routes[key];
    if (!route) throw new Error(`unexpected fetch ${key}`);
    const n = (calls[key] = (calls[key] ?? 0) + 1);
    const handler = Array.isArray(route) ? route[Math.min(n, route.length) - 1]! : route;
    return handler(init);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function Where() {
  const loc = useLocation();
  return <p data-testid="where">{loc.pathname}</p>;
}

const renderAt = (path: string) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/b/:publicId/try" element={<TryPage />} />
        <Route path="/demo/:template" element={<DemoRedirect />} />
        <Route path="*" element={<Where />} />
      </Routes>
    </MemoryRouter>,
  );

beforeEach(() => {
  startCallMock.mockReset();
  startOwnMock.mockReset();
  resetHealth();
  micMock.mockReset();
  loadMock.mockReset();
});
afterEach(() => vi.unstubAllGlobals());

describe("<TryPage>", () => {
  it("shows the business, the try-saying lines and the board", async () => {
    mockApi({ "GET /api/try/abc123": () => json(200, INFO), "GET /api/try/abc123/board": () => json(200, bookings()) });
    renderAt("/b/abc123/try");
    expect(await screen.findByRole("heading", { name: "Example Dental" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Talk to your front desk" })).toBeTruthy();
    expect(screen.getByText(/Kal subah appointment chahiye/)).toBeTruthy();
    expect(await screen.findByText("Ramesh G.")).toBeTruthy();
    expect(screen.getByText("Appointment register")).toBeTruthy();
  });

  it("explains when the voice agent isn't switched on", async () => {
    mockApi({
      "GET /api/try/abc123": () => json(200, { ...INFO, voice: null }),
      "GET /api/try/abc123/board": () => json(200, bookings()),
    });
    renderAt("/b/abc123/try");
    expect(await screen.findByText("The voice agent isn't switched on yet")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Talk to your front desk" })).toBeNull();
  });

  it("says so when the business doesn't exist", async () => {
    mockApi({ "GET /api/try/nope": () => json(404, { detail: "Not found.", code: "NOT_FOUND" }) });
    renderAt("/b/nope/try");
    expect(await screen.findByText("This front desk doesn't exist")).toBeTruthy();
  });

  it("checks the cap, starts the call, shows what's said, and refreshes the board after", async () => {
    let events: CallEvents | undefined;
    const stop = vi.fn();
    startCallMock.mockImplementation(async (_key: string, _asst: string, ev: CallEvents) => {
      events = ev;
      return { stop };
    });
    const fetchMock = mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": [
        () => json(200, bookings()),
        () => json(200, bookings([{ time: "10:30", id: 2, name: "Sita K." }])),
      ],
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () => json(200, { max_call_seconds: 180 }),
    });
    renderAt("/b/abc123/try");
    await screen.findByText("Ramesh G.");

    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    await waitFor(() =>
      expect(startCallMock).toHaveBeenCalledWith("pk_test", "asst_test", expect.any(Object), expect.any(AbortSignal)),
    );
    const [, init] = fetchMock.mock.calls.find(([url, i]) => url === "/api/try/abc123/start" && i?.method === "POST")!;
    expect(init?.headers).toMatchObject({ "X-Requested-With": "catalyst" });

    act(() => events!.onLive());
    expect(await screen.findByRole("button", { name: "End the call" })).toBeTruthy();
    expect(screen.getByText("Live")).toBeTruthy();
    act(() => events!.onTranscript("assistant", "Namaste, Example Dental."));
    expect(screen.getByText("Namaste, Example Dental.")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "End the call" }));
    expect(stop).toHaveBeenCalled();
    act(() => events!.onEnded());
    expect(await screen.findByRole("button", { name: "Talk to your front desk" })).toBeTruthy();
    // The booking made during the call shows up, marked as new.
    expect(await screen.findByText("Sita K.")).toBeTruthy();
    expect(screen.getByText(/New ·/)).toBeTruthy();
  });

  it("on our own stack, starts the call with the URL and token from /start, without the Vapi library", async () => {
    let events: CallEvents | undefined;
    startOwnMock.mockImplementation(async (_url: string, _token: string, ev: CallEvents) => {
      events = ev;
      return { stop: vi.fn() };
    });
    mockApi({
      "GET /api/try/abc123": () => json(200, { ...INFO, voice: { stack: "own" } }),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () =>
        json(200, { stack: "own", max_call_seconds: 120, url: "https://voice.example.test", token: "tok.sig" }),
    });
    renderAt("/b/abc123/try");
    await screen.findByText("Ramesh G.");
    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    await waitFor(() =>
      expect(startOwnMock).toHaveBeenCalledWith(
        "https://voice.example.test",
        "tok.sig",
        expect.any(Object),
        expect.any(AbortSignal),
      ),
    );
    expect(loadMock).not.toHaveBeenCalled();
    expect(startCallMock).not.toHaveBeenCalled();
    act(() => events!.onLive());
    expect(await screen.findByRole("button", { name: "End the call" })).toBeTruthy();
    // No transcripts on this stack: hearing the caller's microphone is what counts.
    act(() => events!.onCallerHeard?.());
    act(() => events!.onEnded());
    expect(await screen.findByRole("button", { name: "Talk to your front desk" })).toBeTruthy();
    expect(screen.queryByText(/no sound from your microphone reached it/)).toBeNull();
  });

  it("falls back to Vapi when /start says our own service is down", async () => {
    startCallMock.mockResolvedValue({ stop: vi.fn() });
    mockApi({
      "GET /api/try/abc123": () => json(200, { ...INFO, voice: { stack: "own" } }),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () =>
        json(200, { stack: "vapi", max_call_seconds: 180, public_key: "pk_fb", assistant_id: "asst_fb", fallback: true }),
    });
    renderAt("/b/abc123/try");
    await screen.findByText("Ramesh G.");
    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    await waitFor(() =>
      expect(startCallMock).toHaveBeenCalledWith("pk_fb", "asst_fb", expect.any(Object), expect.any(AbortSignal)),
    );
    expect(loadMock).toHaveBeenCalled();
    expect(startOwnMock).not.toHaveBeenCalled();
  });

  it("starts our own stack when the service came back after a Vapi fallback page loaded", async () => {
    startOwnMock.mockResolvedValue({ stop: vi.fn() });
    mockApi({
      "GET /api/try/abc123": () => json(200, { ...INFO, voice: { ...INFO.voice, fallback: true } }),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () =>
        json(200, { stack: "own", max_call_seconds: 120, url: "https://voice.example.test", token: "tok.sig" }),
    });
    renderAt("/b/abc123/try");
    await screen.findByText("Ramesh G.");
    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    await waitFor(() =>
      expect(startOwnMock).toHaveBeenCalledWith(
        "https://voice.example.test",
        "tok.sig",
        expect.any(Object),
        expect.any(AbortSignal),
      ),
    );
    expect(startCallMock).not.toHaveBeenCalled();
    expect(screen.queryByText(/Reload the page/)).toBeNull();
  });

  it("asks for a reload only when /start says Vapi but gives no assistant", async () => {
    mockApi({
      "GET /api/try/abc123": () => json(200, { ...INFO, voice: { stack: "own" } }),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () => json(200, { stack: "vapi", max_call_seconds: 120 }),
    });
    renderAt("/b/abc123/try");
    await screen.findByText("Ramesh G.");
    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    expect(await screen.findByText(/Reload the page and try again/)).toBeTruthy();
    expect(startCallMock).not.toHaveBeenCalled();
    expect(startOwnMock).not.toHaveBeenCalled();
  });

  it("says the microphone wasn't heard when the call ends by itself before the caller spoke", async () => {
    let events: CallEvents | undefined;
    startCallMock.mockImplementation(async (_key: string, _asst: string, ev: CallEvents) => {
      events = ev;
      return { stop: vi.fn() };
    });
    mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () => json(200, { max_call_seconds: 180 }),
    });
    renderAt("/b/abc123/try");
    await screen.findByText("Ramesh G.");
    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    await waitFor(() => expect(startCallMock).toHaveBeenCalled());
    act(() => events!.onLive());
    act(() => events!.onTranscript("assistant", "Namaste."));
    act(() => events!.onEnded()); // the platform hung up: no caller audio
    expect(await screen.findByText(/no sound from your microphone reached it/)).toBeTruthy();
  });

  it("hangs up when an error resets the page, so no call runs on without an End button", async () => {
    let events: CallEvents | undefined;
    const stop = vi.fn();
    startCallMock.mockImplementation(async (_key: string, _asst: string, ev: CallEvents) => {
      events = ev;
      return { stop };
    });
    mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () => json(200, { max_call_seconds: 180 }),
    });
    renderAt("/b/abc123/try");
    await screen.findByText("Ramesh G.");
    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    await waitFor(() => expect(startCallMock).toHaveBeenCalled());
    act(() => events!.onLive());
    await screen.findByRole("button", { name: "End the call" });
    act(() => events!.onError("Something broke."));
    expect(await screen.findByText("Something broke.")).toBeTruthy();
    expect(stop).toHaveBeenCalledTimes(1);
  });

  it("shows the server's sentence when today's minutes are used up, without starting a call", async () => {
    mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () =>
        json(429, { detail: "Today's free demo minutes are used up. Please try again tomorrow.", code: "MINUTES_USED_UP" }),
    });
    renderAt("/b/abc123/try");
    fireEvent.click(await screen.findByRole("button", { name: "Talk to your front desk" }));
    expect(await screen.findByText(/demo minutes are used up/)).toBeTruthy();
    expect(startCallMock).not.toHaveBeenCalled();
  });

  it("loads the voice library before /start, so a library that won't load never uses up a daily call", async () => {
    loadMock.mockReturnValue(new Error("The voice library didn't load. Reload the page."));
    const fetchMock = mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () => json(200, { max_call_seconds: 180 }),
    });
    renderAt("/b/abc123/try");
    fireEvent.click(await screen.findByRole("button", { name: "Talk to your front desk" }));
    expect(await screen.findByText("The voice library didn't load. Reload the page.")).toBeTruthy();
    expect(fetchMock.mock.calls.some(([url]) => url === "/api/try/abc123/start")).toBe(false);
    expect(startCallMock).not.toHaveBeenCalled();
    // A second press tries again (a failed load isn't remembered).
    loadMock.mockReturnValue(undefined);
    startCallMock.mockResolvedValue({ stop: vi.fn() });
    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url === "/api/try/abc123/start")).toBe(true));
  });

  it("asks for the microphone first, so a blocked mic never uses up a daily call", async () => {
    micMock.mockReturnValue(new MicBlockedError());
    const fetchMock = mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () => json(200, { max_call_seconds: 180 }),
    });
    renderAt("/b/abc123/try");
    fireEvent.click(await screen.findByRole("button", { name: "Talk to your front desk" }));
    expect(await screen.findByText(/blocked the microphone/)).toBeTruthy();
    // /start counts the call, so it must not be reached when the mic is blocked.
    expect(fetchMock.mock.calls.some(([url]) => url === "/api/try/abc123/start")).toBe(false);
    expect(startCallMock).not.toHaveBeenCalled();
  });

  it("hangs up a call that connects after the page was closed (no call left running)", async () => {
    let resolveStart: (call: { stop: () => void }) => void = () => {};
    let signal: AbortSignal | undefined;
    startCallMock.mockImplementation((_k: string, _a: string, _ev: CallEvents, sig?: AbortSignal) => {
      signal = sig;
      return new Promise((r) => (resolveStart = r));
    });
    mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () => json(200, { max_call_seconds: 180 }),
    });
    const { unmount } = renderAt("/b/abc123/try");
    fireEvent.click(await screen.findByRole("button", { name: "Talk to your front desk" }));
    await waitFor(() => expect(startCallMock).toHaveBeenCalled());

    unmount(); // the owner leaves while it's still connecting
    expect(signal?.aborted).toBe(true);
    const stop = vi.fn();
    await act(async () => resolveStart({ stop })); // ...and the call connects anyway
    expect(stop).toHaveBeenCalled();
  });

  it("lets the owner cancel while it's connecting", async () => {
    let signal: AbortSignal | undefined;
    startCallMock.mockImplementation((_k: string, _a: string, _ev: CallEvents, sig?: AbortSignal) => {
      signal = sig;
      return new Promise(() => {}); // never connects
    });
    mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(200, { ok: true }),
      "POST /api/try/abc123/start": () => json(200, { max_call_seconds: 180 }),
    });
    renderAt("/b/abc123/try");
    fireEvent.click(await screen.findByRole("button", { name: "Talk to your front desk" }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel the call" }));
    expect(signal?.aborted).toBe(true);
    expect(await screen.findByRole("button", { name: "Talk to your front desk" })).toBeTruthy();
  });

  it("lets the owner cancel while the backend is waking up, without reaching /start", async () => {
    const fetchMock = mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(502, { detail: "waking", code: "INTERNAL" }), // still asleep
      "POST /api/try/abc123/start": () => json(200, { max_call_seconds: 180 }),
    });
    renderAt("/b/abc123/try");
    await screen.findByRole("button", { name: "Talk to your front desk" });
    resetHealth(); // the page has been open a while and the backend has gone back to sleep
    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    expect(await screen.findByText(/Waking up the desk/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel the call" }));
    expect(await screen.findByRole("button", { name: "Talk to your front desk" })).toBeTruthy();
    expect(fetchMock.mock.calls.some(([url]) => url === "/api/try/abc123/start")).toBe(false);
    expect(startCallMock).not.toHaveBeenCalled();
  });

  it("never reaches /start if the page closes while the backend is waking up", async () => {
    const fetchMock = mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => json(502, { detail: "waking", code: "INTERNAL" }),
      "POST /api/try/abc123/start": () => json(200, { max_call_seconds: 180 }),
    });
    const { unmount } = renderAt("/b/abc123/try");
    await screen.findByRole("button", { name: "Talk to your front desk" });
    resetHealth(); // the page has been open a while and the backend has gone back to sleep
    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    expect(await screen.findByText(/Waking up the desk/)).toBeTruthy();
    unmount();
    await new Promise((r) => setTimeout(r, 50));
    expect(fetchMock.mock.calls.some(([url]) => url === "/api/try/abc123/start")).toBe(false);
    expect(startCallMock).not.toHaveBeenCalled();
  });

  it("says calls can't start when nothing forwards to a backend (/healthz 404)", async () => {
    const fetchMock = mockApi({
      "GET /api/try/abc123": () => json(200, INFO),
      "GET /api/try/abc123/board": () => json(200, bookings()),
      "GET /healthz": () => new Response("Not found", { status: 404 }),
      "POST /api/try/abc123/start": () => json(200, { max_call_seconds: 180 }),
    });
    renderAt("/b/abc123/try");
    await screen.findByRole("button", { name: "Talk to your front desk" });
    resetHealth(); // the page has been open a while and the backend has gone back to sleep
    fireEvent.click(screen.getByRole("button", { name: "Talk to your front desk" }));
    expect(await screen.findByText(/isn't connected to a server yet/)).toBeTruthy();
    expect(fetchMock.mock.calls.some(([url]) => url === "/api/try/abc123/start")).toBe(false);
  });

  it("shows an orders board for an orders template", async () => {
    const orders: OrdersBoard = {
      kind: "orders",
      orders: [
        { id: 3, number: "A-102", shop: "Ramesh G.", items: 3, total: "₹2,400", status: "new", source: "phone", created_at: "2026-11-11T10:30:00+05:30" },
        { id: 2, number: "42", shop: "Gupta S.", items: 1, total: "₹650", status: "confirmed", source: "whatsapp", created_at: "2026-11-11T09:30:00+05:30" },
      ],
    };
    mockApi({
      "GET /api/try/w1": () => json(200, { ...INFO, public_id: "w1", template: "wholesale", modules: ["orders"] }),
      "GET /api/try/w1/board": () => json(200, orders),
    });
    renderAt("/b/w1/try");
    expect(await screen.findByText("Today's orders")).toBeTruthy();
    expect(await screen.findByText("A-102 · Ramesh G.")).toBeTruthy();
    expect(screen.getByText("3 items · ₹2,400")).toBeTruthy();
    expect(screen.getByText("#42 · Gupta S.")).toBeTruthy(); // a bare number reads as "#42"
  });
});

describe("<DemoRedirect>", () => {
  it("opens the demo business's test page", async () => {
    mockApi({
      "GET /api/try/demo-clinic": () => json(200, { ...INFO, public_id: "demo-clinic" }),
      "GET /api/try/demo-clinic/board": () => json(200, bookings()),
    });
    renderAt("/demo/clinic");
    expect(await screen.findByRole("heading", { name: "Example Dental" })).toBeTruthy();
  });

  it("treats a malformed template as not found", () => {
    render(
      <MemoryRouter initialEntries={["/demo/../admin"]}>
        <Routes>
          <Route path="/demo/:template" element={<DemoRedirect />} />
          <Route path="*" element={<DemoRedirect />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByText("This page doesn't exist")).toBeTruthy();
  });
});
