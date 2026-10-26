import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import ConnectorsPage from ".";

afterEach(cleanup);

const source = {
  id: "s1", type: "google_drive", name: "Main Drive", config: {}, enabled: false, created_at: "2026-10-01T00:00:00Z",
  document_counts: { indexed: 12, failed: 2 },
  sync: { last_backfill_at: null, last_reconcile_at: null, documents_indexed: 12, documents_failed: 2, last_error: null },
};

it("lists sources, toggles, syncs, and creates", async () => {
  const { calls } = mockFetch({
    "GET /api/admin/settings": () => ({ json: { revision: 1, items: [] } }),
    "GET /api/admin/sources": () => ({ json: [source] }),
    "PATCH /api/admin/sources/s1": () => ({ json: { ...source, enabled: true } }),
    "POST /api/admin/sources/s1/sync": () => ({ status: 202, json: { queued: "source.backfill" } }),
    "POST /api/admin/sources/s1/reconcile": () => ({ status: 202, json: { queued: "source.reconcile" } }),
    "POST /api/admin/sources": () => ({ status: 201, json: source }),
  });
  const user = userEvent.setup();
  renderAt(<ConnectorsPage />);
  expect(await screen.findByText("Main Drive")).toBeInTheDocument();
  expect(screen.getByText("indexed: 12")).toBeInTheDocument();
  expect(screen.getByText("failed: 2")).toBeInTheDocument();

  await user.click(screen.getByRole("switch", { name: "Enable Main Drive" }));
  await waitFor(() => expect(calls.find((c) => c.key === "PATCH /api/admin/sources/s1")?.body).toEqual({ enabled: true }));

  await user.click(screen.getByText("Sync"));
  expect(await screen.findByText("Queued source.backfill for Main Drive")).toBeInTheDocument();
  await user.click(screen.getByText("Reconcile"));
  await waitFor(() => expect(calls.some((c) => c.key === "POST /api/admin/sources/s1/reconcile")).toBe(true));

  await user.type(screen.getByLabelText("Name"), "Second");
  await user.click(screen.getByText("Create source"));
  await waitFor(() =>
    expect(calls.find((c) => c.key === "POST /api/admin/sources")?.body).toEqual({
      type: "google_drive", name: "Second", config: {}, enabled: false,
    }),
  );
});

it("rejects invalid config JSON", async () => {
  mockFetch({
    "GET /api/admin/settings": () => ({ json: { revision: 1, items: [] } }),
    "GET /api/admin/sources": () => ({ json: [] }),
  });
  const user = userEvent.setup();
  renderAt(<ConnectorsPage />);
  await user.type(await screen.findByLabelText("Name"), "X");
  await user.clear(screen.getByLabelText("Config (JSON)"));
  await user.click(screen.getByLabelText("Config (JSON)"));
  await user.paste("nope");
  await user.click(screen.getByText("Create source"));
  expect(await screen.findByText("Config must be a JSON object")).toBeInTheDocument();
});
