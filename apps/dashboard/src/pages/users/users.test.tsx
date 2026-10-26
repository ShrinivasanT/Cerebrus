import { cleanup, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import type { UserOut } from "../../api/types";
import { mockFetch, renderAt } from "../../test/render";
import UsersPage from "./index";
import UserDetailPage from "./UserDetail";

afterEach(cleanup);

const mk = (over: Partial<UserOut>): UserOut => ({
  id: "u1",
  email: "p@x.io",
  name: "Pat",
  status: "pending",
  auth_provider: "password",
  roles: [],
  departments: [],
  created_at: "2026-01-01T00:00:00Z",
  approved_by: null,
  approved_at: null,
  ...over,
});
const roles = [{ id: "r1", name: "admin", description: null }, { id: "r2", name: "member", description: null }];
const depts = [{ id: "d1", name: "eng" }, { id: "d2", name: "ops" }];

describe("UsersPage", () => {
  it("lists users, filters, searches and pages", async () => {
    const urls: string[] = [];
    const orig = globalThis.fetch;
    const m = mockFetch({
      "GET /api/admin/users": () => ({
        json: { items: [mk({})], total: 60, limit: 25, offset: 0 },
      }),
      "GET /api/admin/user-connections": () => ({
        json: [{ user_id: "u1", channels: ["telegram"], providers: ["google_drive", "gmail"] }],
      }),
    });
    const inner = globalThis.fetch;
    globalThis.fetch = (async (i: RequestInfo | URL, init?: RequestInit) => {
      urls.push(String(i));
      return inner(i, init);
    }) as typeof fetch;
    renderAt(<UsersPage />);
    expect(await screen.findByText("p@x.io")).toBeInTheDocument();
    expect(screen.getByText("1-25 of 60")).toBeInTheDocument();
    // Phase 7: what each user has connected.
    expect(await screen.findByText("Telegram")).toBeInTheDocument();
    expect(screen.getByText("Drive")).toBeInTheDocument();
    expect(screen.getByText("Gmail")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Status"), "pending");
    await userEvent.type(screen.getByLabelText("Search"), "pat");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("26-50 of 60");
    const last = urls.filter((u) => u.startsWith("/api/admin/users")).at(-1);
    expect(last).toContain("status=pending");
    expect(last).toContain("q=pat");
    expect(last).toContain("offset=25");
    expect(m.calls.length).toBeGreaterThan(1);
    globalThis.fetch = orig;
  });

  it("approves a pending user and confirms a reject", async () => {
    const m = mockFetch({
      "GET /api/admin/users": () => ({ json: { items: [mk({})], total: 1, limit: 25, offset: 0 } }),
      "POST /api/admin/users/u1/approve": () => ({ json: mk({ status: "active" }) }),
      "POST /api/admin/users/u1/reject": () => ({ json: mk({ status: "disabled" }) }),
    });
    renderAt(<UsersPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(m.calls.some((c) => c.key.endsWith("/reject"))).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Yes, reject" }));
    expect(m.calls.map((c) => c.key)).toEqual(
      expect.arrayContaining(["POST /api/admin/users/u1/approve", "POST /api/admin/users/u1/reject"]),
    );
  });

  it("disables active users and enables disabled ones", async () => {
    const m = mockFetch({
      "GET /api/admin/users": () => ({
        json: {
          items: [mk({ id: "a", email: "a@x.io", status: "active" }), mk({ id: "b", email: "b@x.io", status: "disabled" })],
          total: 2, limit: 25, offset: 0,
        },
      }),
      "POST /api/admin/users/a/disable": () => ({ json: mk({}) }),
      "POST /api/admin/users/b/enable": () => ({ json: mk({}) }),
    });
    renderAt(<UsersPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Disable" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, disable" }));
    await userEvent.click(screen.getByRole("button", { name: "Enable" }));
    const keys = m.calls.map((c) => c.key);
    expect(keys).toContain("POST /api/admin/users/a/disable");
    expect(keys).toContain("POST /api/admin/users/b/enable");
  });

  it("shows an error from the API", async () => {
    mockFetch({ "GET /api/admin/users": () => ({ status: 500, json: { detail: "boom" } }) });
    renderAt(<UsersPage />);
    expect(await screen.findByRole("alert")).toHaveTextContent("boom");
  });
});

describe("UserDetailPage", () => {
  const handlers = (u: UserOut) => ({
    "GET /api/admin/users/u1": () => ({ json: u }),
    "GET /api/admin/users/u1/access": () => ({
      json: { status: "active", principals: ["user:u1", "role:member"], grants: [{ source_type: "google_drive", levels: ["public", "internal"] }] },
    }),
    "GET /api/admin/roles": () => ({ json: roles }),
    "GET /api/admin/departments": () => ({ json: depts }),
  });

  it("shows effective access", async () => {
    mockFetch(handlers(mk({ status: "active", roles: ["member"] })));
    renderAt(<UserDetailPage />, { path: "/users/:userId", route: "/users/u1" });
    const section = await screen.findByRole("region", { name: "Effective access" });
    expect(await within(section).findByText("google_drive")).toBeInTheDocument();
    expect(within(section).getByText("public, internal")).toBeInTheDocument();
    expect(within(section).getByText(/role:member/)).toBeInTheDocument();
  });

  it("saves roles and departments", async () => {
    const m = mockFetch({
      ...handlers(mk({ status: "active", roles: ["member"] })),
      "PUT /api/admin/users/u1/roles": () => ({ json: mk({}) }),
      "PUT /api/admin/users/u1/departments": () => ({ json: mk({}) }),
    });
    renderAt(<UserDetailPage />, { path: "/users/:userId", route: "/users/u1" });
    const rolesForm = await screen.findByRole("form", { name: "Roles editor" });
    await userEvent.click(await within(rolesForm).findByLabelText("admin"));
    await userEvent.click(within(rolesForm).getByRole("button", { name: "Save roles" }));
    const deptForm = screen.getByRole("form", { name: "Departments editor" });
    await userEvent.click(await within(deptForm).findByLabelText("eng"));
    await userEvent.click(within(deptForm).getByRole("button", { name: "Save departments" }));
    expect(m.calls.find((c) => c.key === "PUT /api/admin/users/u1/roles")?.body).toEqual({ roles: ["member", "admin"] });
    expect(m.calls.find((c) => c.key === "PUT /api/admin/users/u1/departments")?.body).toEqual({ departments: ["eng"] });
  });

  it("resets a password for password users only", async () => {
    const m = mockFetch({
      ...handlers(mk({ status: "active" })),
      "PUT /api/admin/users/u1/password": () => ({ status: 204 }),
    });
    renderAt(<UserDetailPage />, { path: "/users/:userId", route: "/users/u1" });
    await userEvent.type(await screen.findByLabelText(/New password/), "brand-new-password");
    await userEvent.click(screen.getByRole("button", { name: "Reset password" }));
    expect(await screen.findByText("Password reset")).toBeInTheDocument();
    expect(m.calls.find((c) => c.key === "PUT /api/admin/users/u1/password")?.body).toEqual({ password: "brand-new-password" });
  });

  it("explains that Google users have no password", async () => {
    mockFetch(handlers(mk({ status: "active", auth_provider: "google" })));
    renderAt(<UserDetailPage />, { path: "/users/:userId", route: "/users/u1" });
    expect(await screen.findByText(/signs in with Google/)).toBeInTheDocument();
  });
});
