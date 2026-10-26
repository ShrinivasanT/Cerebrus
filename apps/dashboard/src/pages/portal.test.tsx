/** Phase 7 user portal: role navigation, Home, Connections, Profile and the onboarding wizard. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { UserOut } from "../api/types";
import * as auth from "../auth";
import { navFor } from "../layout/Shell";
import { routes } from "../routes";
import { mockFetch, renderAt } from "../test/render";
import ConnectionsPage from "./connections";
import HomePage from "./home";
import ProfilePage from "./profile";
import WelcomePage from "./welcome";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const member = (over: Partial<UserOut> = {}): UserOut => ({
  id: "u1",
  email: "alice@demo.test",
  name: "Alice Doe",
  status: "active",
  auth_provider: "password",
  roles: ["member"],
  departments: ["Engineering"],
  created_at: "2026-01-01T00:00:00Z",
  approved_by: null,
  approved_at: null,
  onboarded_at: "2026-10-01T00:00:00Z",
  ...over,
});

function mockAuth(user: UserOut, extra: Partial<auth.AuthState> = {}) {
  const state: auth.AuthState = {
    user,
    status: "authenticated",
    isAdmin: user.roles.includes("admin"),
    login: vi.fn(async () => undefined),
    loginWithGoogle: vi.fn(),
    logout: vi.fn(async () => undefined),
    reloadUser: vi.fn(async () => undefined),
    ...extra,
  };
  vi.spyOn(auth, "useAuth").mockReturnValue(state);
  return state;
}

const channels = [
  { id: "telegram", label: "Telegram", available: true, linked: false, linked_at: null, bot_username: "cb_bot" },
  { id: "whatsapp", label: "WhatsApp", available: false, linked: false, linked_at: null, bot_username: null },
];
const connections = [
  { provider: "google_drive", label: "Google Drive", description: "Your files.", level: "user", status: "connected", account: "alice@demo.test", error: null },
  { provider: "gmail", label: "Gmail", description: "Your mail.", level: "user", status: "not_connected", account: null, error: null },
];
const day = (d: string, n: number) => ({ day: d, messages: n, llm_calls: n * 2, tool_calls: 1, prompt_tokens: 10, completion_tokens: 5, cost: 0.01 });

/** The real route table behind the real AuthProvider, signed in as ``user``. */
function renderApp(path: string, user: UserOut, handlers: Parameters<typeof mockFetch>[0] = {}) {
  mockFetch({
    "POST /api/auth/session/refresh": () => ({
      json: { access_token: "tok", token_type: "bearer", expires_in: 900, user },
    }),
    ...handlers,
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <QueryClientProvider client={client}>
      <auth.AuthProvider>
        <RouterProvider router={router} />
      </auth.AuthProvider>
    </QueryClientProvider>,
  );
  return router;
}

describe("role navigation", () => {
  it("shows users only their own pages and admins an extra My view group", () => {
    const user = navFor(false);
    expect(user.flatMap((g) => g.items.map((i) => i.to))).toEqual(["/home", "/connections", "/my-traces", "/profile"]);
    const admin = navFor(true);
    expect(admin.map((g) => g.section)).toContain("My view");
    expect(admin.flatMap((g) => g.items.map((i) => i.to))).toContain("/users");
  });

  it("sends a non-admin away from admin pages to Home", async () => {
    const router = renderApp("/users", member(), {
      "GET /api/me/usage/summary": () => ({ json: { days: 30, messages: 0, llm_calls: 0, tool_calls: 0, prompt_tokens: 0, completion_tokens: 0, cost: 0, llm_available: true } }),
      "GET /api/me/usage/daily": () => ({ json: [day("2026-10-26", 0)] }),
      "GET /api/me/channels": () => ({ json: channels }),
      "GET /api/me/connections": () => ({ json: connections }),
    });
    await waitFor(() => expect(router.state.location.pathname).toBe("/home"));
    expect(await screen.findByText(/Good (morning|afternoon|evening), Alice/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Users" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Connections" })).toBeInTheDocument();
  });

  it("sends a user who has not onboarded to the wizard", async () => {
    const router = renderApp("/", member({ onboarded_at: null }), {
      "GET /api/me/channels": () => ({ json: channels }),
      "GET /api/me/connections": () => ({ json: connections }),
    });
    await waitFor(() => expect(router.state.location.pathname).toBe("/welcome"));
    expect(await screen.findByText("Welcome, Alice")).toBeInTheDocument();
  });

  it("sends admins from / to the admin console", async () => {
    const router = renderApp("/", member({ roles: ["admin"], onboarded_at: null }), {
      "GET /api/admin/users": () => ({ json: { items: [], total: 0, limit: 25, offset: 0 } }),
      "GET /api/admin/user-connections": () => ({ json: [] }),
    });
    await waitFor(() => expect(router.state.location.pathname).toBe("/users"));
  });
});

describe("Home", () => {
  it("shows the caller's tiles and graph", async () => {
    mockAuth(member());
    mockFetch({
      "GET /api/me/usage/summary": () => ({ json: { days: 30, messages: 1234, llm_calls: 30, tool_calls: 4, prompt_tokens: 900, completion_tokens: 100, cost: 0.4321, llm_available: true } }),
      "GET /api/me/usage/daily": () => ({ json: [day("2026-10-25", 5), day("2026-10-26", 7)] }),
      "GET /api/me/channels": () => ({ json: channels }),
      "GET /api/me/connections": () => ({ json: connections }),
    });
    renderAt(<HomePage />);
    expect(await screen.findByText("1,234")).toBeInTheDocument();
    expect(screen.getByText("$0.4321")).toBeInTheDocument();
    expect(screen.getByText("1,000 tokens")).toBeInTheDocument();
    expect(await screen.findByRole("img", { name: "Daily usage chart" })).toBeInTheDocument();
    expect(await screen.findByText("Link a chat channel")).toBeInTheDocument();
  });

  it("points to Connections when there is no activity", async () => {
    mockAuth(member());
    mockFetch({
      "GET /api/me/usage/summary": () => ({ json: { days: 30, messages: 0, llm_calls: 0, tool_calls: 0, prompt_tokens: 0, completion_tokens: 0, cost: 0, llm_available: false } }),
      "GET /api/me/usage/daily": () => ({ json: [day("2026-10-26", 0)] }),
      "GET /api/me/channels": () => ({ json: channels }),
      "GET /api/me/connections": () => ({ json: connections }),
    });
    renderAt(<HomePage />);
    expect(await screen.findByText("No activity yet")).toBeInTheDocument();
    expect(screen.getByText("LLM usage unavailable")).toBeInTheDocument();
  });
});

describe("Connections", () => {
  it("creates a Telegram link code with an Open in Telegram link", async () => {
    mockAuth(member());
    const { calls } = mockFetch({
      "GET /api/me/channels": () => ({ json: channels }),
      "GET /api/me/connections": () => ({ json: connections }),
      "POST /api/me/link-codes": () => ({
        status: 201,
        json: { code: "ABCDE-FGHJK", expires_at: new Date(Date.now() + 600_000).toISOString(), instructions: "", deep_link: "https://t.me/cb_bot?start=ABCDE-FGHJK" },
      }),
    });
    renderAt(<ConnectionsPage />);
    expect(await screen.findByText("Coming soon")).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: /Link Telegram/ }));
    expect(await screen.findByText("ABCDE-FGHJK")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open in Telegram/ })).toHaveAttribute("href", "https://t.me/cb_bot?start=ABCDE-FGHJK");
    expect(calls.find((c) => c.key === "POST /api/me/link-codes")?.body).toEqual({ channel: "telegram" });
  });

  it("connects and disconnects providers", async () => {
    mockAuth(member());
    const { calls } = mockFetch({
      "GET /api/me/channels": () => ({ json: channels }),
      "GET /api/me/connections": () => ({ json: connections }),
      "POST /api/me/connections/gmail/connect": () => ({ json: { provider: "gmail", redirect_url: null, status: "connected" } }),
      "DELETE /api/me/connections/google_drive": () => ({ status: 204 }),
    });
    renderAt(<ConnectionsPage />, { route: "/?connected=gmail" });
    expect(await screen.findByText(/Gmail is connected/)).toBeInTheDocument();
    expect(await screen.findByText("alice@demo.test", { exact: false })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Connect" }));
    await userEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(calls.some((c) => c.key === "DELETE /api/me/connections/google_drive")).toBe(true));
    expect(calls.some((c) => c.key === "POST /api/me/connections/gmail/connect")).toBe(true);
  });
});

describe("Profile", () => {
  it("shows roles, levels and toolkit access read-only", async () => {
    mockAuth(member());
    mockFetch({
      "GET /api/me/access": () => ({
        json: {
          roles: ["member"],
          departments: ["Engineering"],
          levels: { google_drive: "internal" },
          toolkits: [{ toolkit: "github", label: "GitHub", access: "read", level: "org" }],
        },
      }),
    });
    renderAt(<ProfilePage />);
    expect(await screen.findByText("Engineering")).toBeInTheDocument();
    expect(screen.getByText("internal")).toBeInTheDocument();
    expect(screen.getByText("Read only")).toBeInTheDocument();
    expect(screen.getByText("Shared company account")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /save|edit/i })).not.toBeInTheDocument();
  });
});

describe("Welcome", () => {
  it("lets every step be skipped and records completion", async () => {
    const state = mockAuth(member({ onboarded_at: null }));
    const { calls } = mockFetch({
      "GET /api/me/channels": () => ({ json: channels }),
      "GET /api/me/connections": () => ({ json: connections }),
      "POST /api/me/onboarding/complete": () => ({ json: { onboarded_at: "2026-10-26T00:00:00Z" } }),
    });
    renderAt(<WelcomePage />);
    expect(await screen.findByText("Welcome, Alice")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Skip" }));
    expect(await screen.findByText("Connect your accounts")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Skip" }));
    expect(await screen.findByText("You're all set")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Go to my home/ }));
    await waitFor(() => expect(calls.some((c) => c.key === "POST /api/me/onboarding/complete")).toBe(true));
    await waitFor(() => expect(state.reloadUser).toHaveBeenCalled());
  });
});
