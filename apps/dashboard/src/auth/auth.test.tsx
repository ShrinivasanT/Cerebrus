import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup } from "@testing-library/react";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

import { api } from "../api/client";
import type { UserOut } from "../api/types";
import { mockFetch } from "../test/render";
import { AuthProvider, GOOGLE_START_URL, RequireAdmin, RequireAuth, useAuth } from "./index";

const user = (over: Partial<UserOut> = {}): UserOut => ({
  id: "u1",
  email: "a@x.io",
  name: null,
  status: "active",
  auth_provider: "password",
  roles: ["admin"],
  departments: [],
  created_at: "2026-01-01T00:00:00Z",
  approved_by: null,
  approved_at: null,
  ...over,
});
const session = (u: UserOut) => ({
  json: { access_token: "tok", token_type: "bearer", expires_in: 900, user: u },
});

function Probe() {
  const { status, user: me, login, logout, loginWithGoogle } = useAuth();
  return (
    <div>
      <p>status:{status}</p>
      <p>me:{me?.email ?? "none"}</p>
      <button onClick={() => void login("a@x.io", "pw").catch(() => undefined)}>do-login</button>
      <button onClick={() => void logout()}>do-logout</button>
      <button onClick={loginWithGoogle}>do-google</button>
    </div>
  );
}

function renderApp(initial: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(
    [
      { path: "/login", element: <p>login page</p> },
      { path: "/pending", element: <RequireAuth><p>pending page</p></RequireAuth> },
      {
        path: "/admin",
        element: (
          <RequireAuth>
            <RequireAdmin>
              <p>admin area</p>
            </RequireAdmin>
          </RequireAuth>
        ),
      },
      { path: "/probe", element: <Probe /> },
    ],
    { initialEntries: [initial] },
  );
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <RouterProvider router={router} />
      </AuthProvider>
    </QueryClientProvider>,
  );
}

function spyHeaders() {
  const seen: { url: string; headers: Record<string, string> }[] = [];
  const inner = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    seen.push({ url: String(input), headers: (init?.headers ?? {}) as Record<string, string> });
    return inner(input, init);
  }) as typeof fetch;
  return seen;
}

describe("auth", () => {
  it("restores the session on load with the CSRF header", async () => {
    mockFetch({ "POST /api/auth/session/refresh": () => session(user()) });
    const seen = spyHeaders();
    renderApp("/probe");
    expect(await screen.findByText("status:authenticated")).toBeInTheDocument();
    expect(screen.getByText("me:a@x.io")).toBeInTheDocument();
    expect(seen[0]?.headers["X-CB-Client"]).toBe("dashboard");
    expect(localStorage.length).toBe(0);
  });

  it("is anonymous when there is no session", async () => {
    mockFetch({ "POST /api/auth/session/refresh": () => ({ status: 401, json: { detail: "no" } }) });
    renderApp("/probe");
    expect(await screen.findByText("status:anonymous")).toBeInTheDocument();
  });

  it("logs in, sends the bearer token afterwards, and logs out", async () => {
    const m = mockFetch({
      "POST /api/auth/session/refresh": () => ({ status: 401, json: { detail: "no" } }),
      "POST /api/auth/session/login": () => session(user()),
      "POST /api/auth/session/logout": () => ({ status: 204 }),
      "GET /api/ping": () => ({ json: { ok: true } }),
    });
    const seen = spyHeaders();
    renderApp("/probe");
    await screen.findByText("status:anonymous");
    await userEvent.click(screen.getByText("do-login"));
    await screen.findByText("status:authenticated");
    expect(m.calls.find((c) => c.key === "POST /api/auth/session/login")?.body).toEqual({
      email: "a@x.io",
      password: "pw",
    });
    await api("/ping");
    expect(seen.at(-1)?.headers.Authorization).toBe("Bearer tok");
    await userEvent.click(screen.getByText("do-logout"));
    await screen.findByText("status:anonymous");
    expect(m.calls.some((c) => c.key === "POST /api/auth/session/logout")).toBe(true);
  });

  it("starts Google sign-in by navigating", async () => {
    mockFetch({ "POST /api/auth/session/refresh": () => ({ status: 401, json: {} }) });
    const assign = vi.fn();
    const original = window.location;
    Object.defineProperty(window, "location", { value: { ...original, assign }, writable: true });
    renderApp("/probe");
    await screen.findByText("status:anonymous");
    await userEvent.click(screen.getByText("do-google"));
    expect(assign).toHaveBeenCalledWith(GOOGLE_START_URL);
    Object.defineProperty(window, "location", { value: original, writable: true });
  });

  it("redirects anonymous users to /login", async () => {
    mockFetch({ "POST /api/auth/session/refresh": () => ({ status: 401, json: {} }) });
    renderApp("/admin");
    expect(await screen.findByText("login page")).toBeInTheDocument();
  });

  it("sends pending users to /pending but lets them see it", async () => {
    mockFetch({ "POST /api/auth/session/refresh": () => session(user({ status: "pending", roles: [] })) });
    renderApp("/admin");
    expect(await screen.findByText("pending page")).toBeInTheDocument();
  });

  it("shows a no-access message to non-admins and the page to admins", async () => {
    mockFetch({ "POST /api/auth/session/refresh": () => session(user({ roles: ["member"] })) });
    const first = renderApp("/admin");
    expect(await screen.findByText("No access")).toBeInTheDocument();
    first.unmount();
    mockFetch({ "POST /api/auth/session/refresh": () => session(user()) });
    renderApp("/admin");
    await waitFor(() => expect(screen.getByText("admin area")).toBeInTheDocument());
  });
});
