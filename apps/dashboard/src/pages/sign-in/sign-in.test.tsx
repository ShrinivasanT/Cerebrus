import { cleanup, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import SignInSettingsPage from ".";

afterEach(cleanup);

const mk = (key: string, group: string, type: string, label: string, extra = {}) => ({
  key, group, type, label, help: "", choices: [], min: null, max: null, secret: false, services: [],
  warning: "", source: "default", value: null, is_set: false, hint: null, updated_at: null, updated_by: null, ...extra,
});

it("shows the redirect URI and both groups", async () => {
  const { calls } = mockFetch({
    "GET /api/admin/settings": () => ({ json: { revision: 1, items: [] } }),
  });
  renderAt(<SignInSettingsPage />);
  expect(screen.getByText(`${window.location.origin}/api/auth/google/callback`)).toBeInTheDocument();
  await screen.findAllByText(/Config revision/);
  expect(calls.length).toBe(2);
});

it("renders oidc and signup controls", async () => {
  mockFetch({
    "GET /api/admin/settings": () => ({
      json: {
        revision: 1,
        items: [
          mk("oidc.client_secret", "oidc", "str", "Google OAuth client secret", { secret: true, is_set: true, hint: "…wxyz", source: "db" }),
          mk("signup.password_enabled", "signup", "bool", "Email/password signup", { value: true }),
        ],
      },
    }),
  });
  renderAt(<SignInSettingsPage />);
  expect((await screen.findAllByText("set …wxyz")).length).toBeGreaterThan(0);
  expect((await screen.findAllByRole("switch", { name: "Email/password signup" })).length).toBeGreaterThan(0);
});
