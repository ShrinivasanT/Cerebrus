import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import AuditPage from ".";

afterEach(cleanup);

const entry = (i: number) => ({
  id: `id${i}`, actor_user_id: null, action: `act.${i}`, target_type: "source", target_id: null,
  metadata: { k: "v" }, created_at: "2026-10-25T10:00:00Z",
});

it("filters and loads more", async () => {
  const urls: string[] = [];
  const first = Array.from({ length: 50 }, (_, i) => entry(i));
  const { calls } = mockFetch({
    "GET /api/admin/audit": () => {
      urls.push("x");
      return { json: { items: urls.length === 1 ? first : [entry(99)], limit: 50, offset: 0 } };
    },
  });
  const user = userEvent.setup();
  renderAt(<AuditPage />);
  expect(await screen.findByText("act.0")).toBeInTheDocument();
  await user.click(screen.getByText("Load more"));
  expect(await screen.findByText("act.99")).toBeInTheDocument();
  expect(screen.queryByText("Load more")).not.toBeInTheDocument();
  expect(calls.length).toBe(2);
  await user.type(screen.getByLabelText("Action"), "source.sync");
  await user.click(screen.getByText("Apply"));
  await waitFor(() => expect(calls.length).toBe(3));
});
