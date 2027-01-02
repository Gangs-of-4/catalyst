import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { Toaster } from "sonner";
import { afterEach, describe, expect, it, vi } from "vitest";

import { HomePage } from "./home";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const ME = {
  user: { name: "Test Owner", email: "owner@example.com" },
  business: { name: "Example Dental", template: "clinic", public_id: "abc123", labels: { tenant: "Clinic" } },
};

function mockApi(routes: Record<string, () => Response>) {
  const fetchMock = vi.fn<typeof fetch>(async (input) => {
    const handler = routes[String(input)];
    if (!handler) throw new Error(`unexpected fetch ${String(input)}`);
    return handler();
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function Where() {
  const loc = useLocation();
  return <p data-testid="where">{loc.pathname + loc.search}</p>;
}

const renderHome = () =>
  render(
    <MemoryRouter initialEntries={["/home"]}>
      <Routes>
        <Route path="/home" element={<HomePage />} />
        <Route path="*" element={<Where />} />
      </Routes>
    </MemoryRouter>,
  );

afterEach(() => vi.unstubAllGlobals());

describe("<HomePage>", () => {
  it("shows the logged-in owner's business", async () => {
    mockApi({ "/api/me": () => json(200, ME) });
    renderHome();
    expect(await screen.findByRole("heading", { name: "Example Dental" })).toBeTruthy();
    expect(screen.getByText("Hello, Test")).toBeTruthy();
    expect(screen.getByText("owner@example.com")).toBeTruthy();
    expect(screen.getByText("Your clinic")).toBeTruthy();
    // A clear next step: the business's own test page.
    expect(screen.getByRole("link", { name: "Open your test page" }).getAttribute("href")).toBe("/b/abc123/try");
  });

  it("sends a logged-out visitor to login, coming back here after", async () => {
    mockApi({ "/api/me": () => json(401, { detail: "Please log in to continue.", code: "UNAUTHENTICATED" }) });
    renderHome();
    expect((await screen.findByTestId("where")).textContent).toBe("/login?next=/home");
  });

  it("logs out and goes to the login page", async () => {
    const fetchMock = mockApi({ "/api/me": () => json(200, ME), "/api/logout": () => json(200, { ok: true }) });
    renderHome();
    fireEvent.click(await screen.findByRole("button", { name: "Log out" }));
    expect((await screen.findByTestId("where")).textContent).toBe("/login");
    const [, init] = fetchMock.mock.calls.find(([url]) => url === "/api/logout")!;
    expect(init?.method).toBe("POST");
    expect(init?.headers).toMatchObject({ "X-Requested-With": "catalyst" });
  });

  it("says so and stays when logging out fails, because they are still logged in", async () => {
    mockApi({ "/api/me": () => json(200, ME), "/api/logout": () => json(500, { detail: "Something went wrong.", code: "INTERNAL" }) });
    render(<Toaster />);
    renderHome();
    fireEvent.click(await screen.findByRole("button", { name: "Log out" }));
    expect(await screen.findByText("Couldn't log out just now. Please try again.")).toBeTruthy();
    expect(screen.queryByTestId("where")).toBeNull();
    expect((screen.getByRole("button", { name: "Log out" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("goes to the login page when the session was already gone", async () => {
    mockApi({
      "/api/me": () => json(200, ME),
      "/api/logout": () => json(401, { detail: "Please log in to continue.", code: "UNAUTHENTICATED" }),
    });
    renderHome();
    fireEvent.click(await screen.findByRole("button", { name: "Log out" }));
    expect((await screen.findByTestId("where")).textContent).toBe("/login");
  });

  it("offers a retry when the backend can't be reached", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    renderHome();
    expect(await screen.findByText("Your account didn't load")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Try again/ })).toBeTruthy();
  });

  it("opens edit account dialog and updates user name", async () => {
    const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
      if (String(input) === "/api/me") {
        if (init?.method === "PATCH") {
          return json(200, { user: { name: "Updated Name", email: "owner@example.com" } });
        }
        return json(200, ME);
      }
      throw new Error(`unexpected fetch ${String(input)}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderHome();
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    expect(await screen.findByRole("heading", { name: "Edit account" })).toBeTruthy();
    const nameInput = screen.getByLabelText("Your name");
    fireEvent.change(nameInput, { target: { value: "Updated Name" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Updated Name")).toBeTruthy();
  });

  it("checks a new password before sending it, then says other devices are logged out", async () => {
    let sent: unknown = null;
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(async (_input, init) => {
        if (init?.method === "PATCH") sent = JSON.parse(String(init.body));
        return json(200, init?.method === "PATCH" ? { user: ME.user } : ME);
      }),
    );
    render(<Toaster />);
    renderHome();
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const type = (label: string, value: string) =>
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    const save = () => fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    type("Current password", "correct horse");
    type("New password", "password123");
    type("Confirm new password", "password123");
    save();
    expect(await screen.findByText(/too easy to guess/)).toBeTruthy();

    type("New password", "correct horse");
    type("Confirm new password", "correct horse");
    save();
    expect(await screen.findByText(/different from your current one/)).toBeTruthy();
    expect(sent).toBeNull();

    type("New password", "battery staple 9");
    type("Confirm new password", "battery staple 9");
    save();
    expect(await screen.findByText("Password changed. Your other devices are logged out.")).toBeTruthy();
    expect(sent).toEqual({ current_password: "correct horse", new_password: "battery staple 9" });
  });
});
