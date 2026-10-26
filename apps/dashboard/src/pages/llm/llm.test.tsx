import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import LlmPage from ".";

afterEach(cleanup);

const item = {
  key: "llm.embedding_model", group: "llm", type: "str", label: "Embedding model", help: "", choices: [],
  min: null, max: null, secret: false, services: [], warning: "Changing it needs a full re-index",
  source: "env", value: "openai/emb", is_set: true, hint: null, updated_at: null, updated_by: null,
};

it("shows llm settings and runs the gateway test", async () => {
  const { calls } = mockFetch({
    "GET /api/admin/settings": () => ({ json: { revision: 1, items: [item] } }),
    "POST /api/admin/llm/test": () => ({
      json: { model: "openai/gpt", prompt_tokens: 5, completion_tokens: 2, total_tokens: 7, cost_usd: 0.000123, fallback_used: true },
    }),
  });
  renderAt(<LlmPage />);
  expect(await screen.findByText("Changing it needs a full re-index")).toBeInTheDocument();
  await userEvent.click(screen.getByText("Test gateway"));
  expect(await screen.findByText("openai/gpt")).toBeInTheDocument();
  expect(screen.getByText("fallback used")).toBeInTheDocument();
  expect(calls.some((c) => c.key === "POST /api/admin/llm/test")).toBe(true);
});

it("shows a test failure", async () => {
  mockFetch({
    "GET /api/admin/settings": () => ({ json: { revision: 1, items: [] } }),
    "POST /api/admin/llm/test": () => ({ status: 502, json: { detail: "gateway down" } }),
  });
  renderAt(<LlmPage />);
  await userEvent.click(await screen.findByText("Test gateway"));
  expect(await screen.findByText("gateway down")).toBeInTheDocument();
});
