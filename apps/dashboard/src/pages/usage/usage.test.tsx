import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import UsagePage from ".";

afterEach(cleanup);

beforeAll(() => {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

const handlers = {
  "GET /api/admin/usage/summary": () => ({
    json: { days: 30, spend: 12.5, prompt_tokens: 1000, completion_tokens: 500, requests: 42, failed: 3, by_service: [], by_model: [] },
  }),
  "GET /api/admin/usage/daily": () => ({
    json: [{ day: "2026-10-24", group: "agent", spend: 1, prompt_tokens: 1, completion_tokens: 1, requests: 1, failed: 0 }],
  }),
  "GET /api/admin/usage/users": () => ({ json: [{ user_id: "u1", email: "alice@x.com", spend: 3, requests: 10, tokens: 999 }] }),
  "GET /api/admin/usage/budgets": () => ({
    json: [{ key_alias: "agent", spend: 5, max_budget: 10, budget_duration: "30d", budget_reset_at: null }],
  }),
};

it("renders tiles, users and budgets and reacts to the days selector", async () => {
  const { calls } = mockFetch(handlers);
  renderAt(<UsagePage />);
  expect(await screen.findByText("$12.50")).toBeInTheDocument();
  expect(screen.getByText("42")).toBeInTheDocument();
  expect(await screen.findByText("alice@x.com")).toBeInTheDocument();
  expect(await screen.findByRole("progressbar", { name: "agent budget used" })).toHaveAttribute("aria-valuenow", "50");
  expect(await screen.findByRole("img", { name: "Daily spend chart" })).toBeInTheDocument();
  await userEvent.selectOptions(screen.getByLabelText("Period"), "7");
  await waitFor(() => expect(calls.filter((c) => c.key === "GET /api/admin/usage/summary").length).toBe(2));
});

it("shows the not-configured message", async () => {
  const off = () => ({ status: 503, json: { detail: "usage data is not configured" } });
  mockFetch({
    "GET /api/admin/usage/summary": off,
    "GET /api/admin/usage/daily": off,
    "GET /api/admin/usage/users": off,
    "GET /api/admin/usage/budgets": off,
  });
  renderAt(<UsagePage />);
  expect(await screen.findByText("usage data is not configured")).toBeInTheDocument();
});
