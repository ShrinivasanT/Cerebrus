import { cleanup, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import ServicesPage from ".";

afterEach(cleanup);

it("shows state badges and health", async () => {
  mockFetch({
    "GET /api/admin/services": () => ({
      json: [
        { service: "agent", current_revision: 5, applied_revision: 5, ok: true, error_code: null, reported_at: null, state: "applied", healthy: true },
        { service: "channel-gateway", current_revision: 5, applied_revision: 4, ok: false, error_code: "telegram_unauthorized", reported_at: null, state: "error", healthy: false },
        { service: "brain", current_revision: 5, applied_revision: null, ok: null, error_code: null, reported_at: null, state: "never", healthy: null },
      ],
    }),
  });
  renderAt(<ServicesPage />);
  expect(await screen.findByText("applied")).toHaveClass("ok");
  expect(screen.getByText("error")).toHaveClass("danger");
  expect(screen.getByText("telegram_unauthorized")).toBeInTheDocument();
  expect(screen.getByText("down")).toBeInTheDocument();
  expect(screen.getByText("n/a")).toBeInTheDocument();
});
