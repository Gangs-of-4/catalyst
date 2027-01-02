import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DeskPage } from "@/pages/desk";

import type { Order, Product } from "./api";

// Fictional only (CLAUDE.md rule 6).
const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const ME = {
  user: { name: "Test Owner", email: "owner@example.com" },
  business: { name: "Example Traders", template: "wholesale", public_id: "abc123", labels: { booking: "Order" } },
};

const PRODUCTS: Product[] = [
  { id: 1, name: "ORS powder orange", pack_size: "21 g sachet", rate_paise: 2200, rate: "₹22", in_stock: true, active: true },
  { id: 2, name: "Cotton roll", pack_size: "100 g", rate_paise: 5800, rate: "₹58", in_stock: false, active: true },
];

const order = (over: Partial<Order>): Order => ({
  id: 1,
  number: 14,
  shop_name: "Example Stores",
  contact_name: "Test Contact",
  phone: "+919000000005",
  notes: null,
  status: "new",
  next: ["confirmed", "cancelled"],
  source: "whatsapp",
  items: [{ product_id: 1, name: "ORS powder orange", pack_size: "21 g sachet", qty: 10, rate_paise: 2200, rate: "₹22", amount: "₹220" }],
  total_paise: 22000,
  total: "₹220",
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  ...over,
});

const ORDERS = [
  order({}),
  order({ id: 2, number: 13, shop_name: "Second Shop", status: "delivered", next: [], source: "phone" }),
];

type Handler = (init?: RequestInit) => Response;

function mockApi(overrides: Record<string, Handler> = {}) {
  const routes: Record<string, Handler> = {
    "/api/me": () => json(200, ME),
    "/api/desk/day": () => json(404, { detail: "This business doesn't keep a schedule.", code: "NOT_FOUND" }),
    "/api/orders": () => json(200, { orders: ORDERS, next_before_id: null }),
    "/api/catalog": () => json(200, { products: PRODUCTS }),
    "/api/inbox": () => json(200, []),
    "/api/calls": () => json(200, []),
    "/api/stats": () => json(200, { sentence: "", urgent_open: 0, callbacks_open: 0, appointments: 0, calls: 0 }),
    ...overrides,
  };
  const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input);
    const handler = routes[url] ?? routes[url.split("?")[0]!];
    if (!handler) throw new Error(`unexpected fetch ${url}`);
    return handler(init);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function renderDesk() {
  return render(
    <MemoryRouter initialEntries={["/desk"]}>
      <Routes>
        <Route path="/desk" element={<DeskPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

const posts = (fetchMock: ReturnType<typeof mockApi>, url: string) =>
  fetchMock.mock.calls.filter(([u, init]) => u === url && init?.method === "POST").map(([, init]) => JSON.parse(String(init!.body)));

async function openNewOrder() {
  fireEvent.click(await screen.findByRole("button", { name: /New order/ }));
  return screen.findByRole("dialog", { name: "New order" });
}

function fillOrder(dialog: HTMLElement) {
  fireEvent.change(within(dialog).getByLabelText("Shop name"), { target: { value: "Example Stores" } });
  fireEvent.change(within(dialog).getByLabelText("Product 1"), { target: { value: "ors" } });
  fireEvent.click(within(dialog).getByRole("button", { name: /ORS powder orange/ }));
  fireEvent.change(within(dialog).getByLabelText("Qty for product 1"), { target: { value: "10" } });
}

afterEach(() => vi.unstubAllGlobals());

describe("order board (wholesale desk)", () => {
  it("shows open orders by default, with today's counts", async () => {
    mockApi();
    renderDesk();
    expect(await screen.findByRole("heading", { name: "Example Traders" })).toBeTruthy();
    const list = screen.getByRole("list", { name: "Orders" });
    expect(within(list).getByText("Example Stores")).toBeTruthy();
    expect(within(list).queryByText("Second Shop")).toBeNull(); // delivered: under "Done"

    fireEvent.click(screen.getByRole("button", { name: /^Done/ }));
    expect(within(screen.getByRole("list", { name: "Orders" })).getByText("Second Shop")).toBeTruthy();
  });

  it("moves an order to its next status with one button", async () => {
    const fetchMock = mockApi({ "/api/orders/1/status": () => json(200, order({ status: "confirmed" })) });
    renderDesk();
    fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(posts(fetchMock, "/api/orders/1/status")).toEqual([{ status: "confirmed" }]));
  });

  it("cancels only from the menu, after asking", async () => {
    const fetchMock = mockApi({ "/api/orders/1/status": () => json(200, order({ status: "cancelled" })) });
    renderDesk();
    const more = await screen.findByRole("button", { name: "More for order 14" });
    fireEvent.pointerDown(more, { button: 0, ctrlKey: false, pointerType: "mouse" });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Cancel order" }));
    const dialog = await screen.findByRole("dialog", { name: "Cancel this order?" });
    expect(posts(fetchMock, "/api/orders/1/status")).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel order" }));
    await waitFor(() => expect(posts(fetchMock, "/api/orders/1/status")).toEqual([{ status: "cancelled" }]));
  });

  it("updates an order loaded with 'Show older orders' after its status changes", async () => {
    const olderOrder = order({ id: 9, number: 3, shop_name: "Older Shop", status: "confirmed", next: ["dispatched", "cancelled"] });
    const fetchMock = mockApi({
      "/api/orders": () => json(200, { orders: ORDERS, next_before_id: 2 }),
      "/api/orders?limit=50&before_id=2": () => json(200, { orders: [olderOrder], next_before_id: null }),
      "/api/orders/9/status": () => json(200, { ...olderOrder, status: "dispatched", next: ["delivered"] }),
    });
    renderDesk();
    fireEvent.click(await screen.findByRole("button", { name: /Show older orders/ }));
    const card = (await screen.findByText("Older Shop")).closest("li")!;
    fireEvent.click(within(card).getByRole("button", { name: "Mark dispatched" }));

    await waitFor(() => expect(within(card).getByText("Dispatched")).toBeTruthy());
    expect(within(card).getByRole("button", { name: "Mark delivered" })).toBeTruthy();
    expect(posts(fetchMock, "/api/orders/9/status")).toEqual([{ status: "dispatched" }]);
  });

  it("keeps the cancel dialog open when cancelling fails", async () => {
    const fetchMock = mockApi({ "/api/orders/1/status": () => json(409, { detail: "That order has already moved on.", code: "INVALID_TRANSITION" }) });
    renderDesk();
    fireEvent.pointerDown(await screen.findByRole("button", { name: "More for order 14" }), { button: 0, ctrlKey: false, pointerType: "mouse" });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Cancel order" }));
    const dialog = await screen.findByRole("dialog", { name: "Cancel this order?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel order" }));
    await waitFor(() => expect(posts(fetchMock, "/api/orders/1/status")).toHaveLength(1));
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.getByRole("dialog", { name: "Cancel this order?" })).toBeTruthy();
  });

  it("adds an order from the sheet, with a running total", async () => {
    const fetchMock = mockApi({ "/api/orders": (init) => (init?.method === "POST" ? json(200, order({ id: 3, number: 15 })) : json(200, { orders: ORDERS, next_before_id: null })) });
    renderDesk();
    const dialog = await openNewOrder();
    fillOrder(dialog);
    expect(within(dialog).getAllByText("₹220").length).toBeGreaterThan(0);
    fireEvent.click(within(dialog).getByRole("button", { name: /Save order/ }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const [body] = posts(fetchMock, "/api/orders");
    expect(body).toMatchObject({ shop_name: "Example Stores", items: [{ product_id: 1, qty: 10 }], source: "walk_in", allow_duplicate: false });
    expect(typeof body.idempotency_key).toBe("string");
  });

  it("won't pick an out-of-stock product", async () => {
    mockApi();
    renderDesk();
    const dialog = await openNewOrder();
    fireEvent.change(within(dialog).getByLabelText("Product 1"), { target: { value: "cotton" } });
    const option = within(dialog).getByRole("button", { name: /Cotton roll/ }) as HTMLButtonElement;
    expect(option.disabled).toBe(true);
    expect(within(option).getByText("Out of stock")).toBeTruthy();
  });

  it("keeps the draft when the sheet is closed", async () => {
    mockApi();
    renderDesk();
    const dialog = await openNewOrder();
    fillOrder(dialog);
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: /Continue order · ₹220/ }));
    const again = await screen.findByRole("dialog", { name: "New order" });
    expect((within(again).getByLabelText("Shop name") as HTMLInputElement).value).toBe("Example Stores");
  });

  it("points to the open duplicate and can still save a new one with the same key", async () => {
    let n = 0;
    const fetchMock = mockApi({
      "/api/orders": (init) => {
        if (init?.method !== "POST") return json(200, { orders: ORDERS, next_before_id: null });
        return ++n === 1
          ? json(409, { detail: "That order is already open.", code: "DUPLICATE_ORDER", alternatives: [order({})] })
          : json(200, order({ id: 4, number: 16 }));
      },
    });
    renderDesk();
    const dialog = await openNewOrder();
    fillOrder(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: /Save order/ }));
    expect(await within(dialog).findByText(/Order #14 for Example Stores with the same items is still open/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Save as a new order" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const [first, second] = posts(fetchMock, "/api/orders");
    expect(second.allow_duplicate).toBe(true);
    expect(second.idempotency_key).toBe(first.idempotency_key);
  });

  it("saves again by itself once when two orders took the same number", async () => {
    let n = 0;
    const fetchMock = mockApi({
      "/api/orders": (init) => {
        if (init?.method !== "POST") return json(200, { orders: ORDERS, next_before_id: null });
        return ++n === 1 ? json(409, { detail: "Please save again.", code: "TRY_AGAIN" }) : json(200, order({ id: 5, number: 17 }));
      },
    });
    renderDesk();
    const dialog = await openNewOrder();
    fillOrder(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: /Save order/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(posts(fetchMock, "/api/orders")).toHaveLength(2);
  });

  it("says so when a try that got no answer had saved the order as it was before the change", async () => {
    let n = 0;
    const saved = order({ id: 6, number: 18, contact_name: null, phone: null, source: "walk_in" }); // 10 packs, ₹220
    const fetchMock = mockApi({
      "/api/orders": (init) => {
        if (init?.method !== "POST") return json(200, { orders: ORDERS, next_before_id: null });
        if (++n === 1) throw new TypeError("Failed to fetch"); // saved, but the answer never arrived
        return json(200, n === 2 ? saved : order({ id: 7, number: 19 }));
      },
    });
    renderDesk();
    const dialog = await openNewOrder();
    fillOrder(dialog);
    const save = within(dialog).getByRole("button", { name: /Save order/ });
    fireEvent.click(save);
    await within(dialog).findByText(/Can't reach Catalyst/);
    fireEvent.change(within(dialog).getByLabelText("Qty for product 1"), { target: { value: "20" } });
    fireEvent.click(save);
    expect(await within(dialog).findByText(/Your first try was saved as order #18 for Example Stores \(₹220\)/)).toBeTruthy();

    fireEvent.click(within(dialog).getByRole("button", { name: "Save as a new order" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const [first, second, third] = posts(fetchMock, "/api/orders");
    expect(second.idempotency_key).toBe(first.idempotency_key); // a new key here could save it twice unasked
    expect(third.idempotency_key).not.toBe(first.idempotency_key);
    expect(third).toMatchObject({ items: [{ product_id: 1, qty: 20 }], allow_duplicate: true });
  });

  it("just saves again when the same order is resent after no answer", async () => {
    let n = 0;
    mockApi({
      "/api/orders": (init) => {
        if (init?.method !== "POST") return json(200, { orders: ORDERS, next_before_id: null });
        if (++n === 1) throw new TypeError("Failed to fetch");
        return json(200, order({ id: 6, number: 18, contact_name: null, source: "walk_in" }));
      },
    });
    renderDesk();
    const dialog = await openNewOrder();
    fillOrder(dialog);
    fireEvent.change(within(dialog).getByLabelText("Shop name"), { target: { value: " Example   Stores " } });
    fireEvent.change(within(dialog).getByLabelText(/Mobile number/), { target: { value: "090000 00005" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /Save order/ }));
    await within(dialog).findByText(/Can't reach Catalyst/);
    fireEvent.click(within(dialog).getByRole("button", { name: /Save order/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("asks for the shop and a product before sending", async () => {
    const fetchMock = mockApi();
    renderDesk();
    const dialog = await openNewOrder();
    fireEvent.click(within(dialog).getByRole("button", { name: /Save order/ }));
    expect(await within(dialog).findByText("Please write the shop's name.")).toBeTruthy();
    expect(within(dialog).getByText("Add at least one product.")).toBeTruthy();
    expect(posts(fetchMock, "/api/orders")).toHaveLength(0);
  });
});

describe("order board with more than one page", () => {
  /** A backend holding orders 1..n, served newest first in pages like GET /api/orders. */
  function backend(n: number) {
    const store = { orders: [] as Order[] };
    const add = (count: number) => {
      for (let i = 0; i < count; i++) {
        const id = store.orders.length + 1;
        store.orders.push(order({ id, number: id, shop_name: `Shop ${id}` }));
      }
    };
    add(n);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const fetchMock = mockApi();
    const reply = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (input, init) => {
      const url = new URL(String(input), "http://x");
      if (url.pathname !== "/api/orders") return reply(input, init);
      const before = Number(url.searchParams.get("before_id")) || Infinity;
      const found = store.orders.filter((o) => o.id < before).reverse();
      const page = found.slice(0, 50);
      return json(200, { orders: page, next_before_id: found.length > 50 ? page.at(-1)!.id : null });
    });
    return { store, add };
  }
  const shown = () => within(screen.getByRole("list", { name: "Orders" })).getAllByRole("listitem").filter((li) => /Shop \d/.test(li.textContent ?? ""));
  const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
  const newCount = () => screen.getByText("New", { selector: "dt" }).parentElement!.textContent;

  afterEach(() => vi.useRealTimers());

  it("keeps orders that new ones push off the newest page", async () => {
    const { add } = backend(48);
    renderDesk();
    await screen.findByText("Shop 1");
    add(7);
    await pass(5100);
    expect(screen.getByText("Shop 55")).toBeTruthy();
    expect(screen.getByText("Shop 1")).toBeTruthy();
    expect(shown()).toHaveLength(55);
    expect(newCount()).toBe("New55");
    expect(screen.queryByText(/Numbers here count/)).toBeNull(); // everything is loaded
  });

  it("says what the numbers count while older orders aren't loaded, and leaves no gap", async () => {
    const { add } = backend(60);
    renderDesk();
    await screen.findByText("Shop 60");
    expect(screen.getByText(/Numbers here count the newest 50 orders/)).toBeTruthy();
    add(3);
    await pass(5100);
    fireEvent.click(screen.getByRole("button", { name: /Show older orders/ }));
    await screen.findByText("Shop 1");
    expect(shown()).toHaveLength(63);
    expect(newCount()).toBe("New63");
    expect(screen.queryByText(/Numbers here count/)).toBeNull();
  });

  it("starts again from the newest page after missing a whole page of orders", async () => {
    const { add } = backend(10);
    renderDesk();
    await screen.findByText("Shop 10");
    add(70);
    await pass(5100);
    expect(shown()).toHaveLength(50);
    fireEvent.click(screen.getByRole("button", { name: /Show older orders/ }));
    await screen.findByText("Shop 1");
    expect(shown()).toHaveLength(80);
  });

  it("picks up changes made elsewhere to orders below the newest page", async () => {
    const { store, add } = backend(50);
    renderDesk();
    await screen.findByText("Shop 1");
    add(1);
    await pass(5100);
    expect(screen.getByText("Shop 1")).toBeTruthy();
    store.orders[0] = { ...store.orders[0]!, status: "delivered", next: [] };
    await pass(60_000);
    expect(screen.queryByText("Shop 1")).toBeNull(); // no longer open
    expect(newCount()).toBe("New50");
  });
});
