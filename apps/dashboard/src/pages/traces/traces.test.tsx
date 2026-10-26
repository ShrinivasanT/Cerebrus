import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";

import { mockFetch, renderAt } from "../../test/render";
import TracesPage from ".";
import TraceDetailPage, { buildRows, formatMs } from "./TraceDetail";

afterEach(cleanup);

const trace = {
  trace_id: "t1",
  spans: [
    { span_id: "a", parent_id: null, span: "agent.message", service: "agent", started_at: "2026-10-25T10:00:00Z", duration_ms: 1000, status: "ok", user_id: null, attrs: { outcome: "answered" } },
    { span_id: "b", parent_id: "a", span: "brain.search", service: "agent", started_at: "2026-10-25T10:00:00.100Z", duration_ms: 200, status: "ok", user_id: null, attrs: { result_count: 3 } },
  ],
  llm_calls: [
    { request_id: "r1", key_alias: "agent", model_group: "chat", model: "gpt-x", started_at: "2026-10-25T10:00:00.400Z", duration_ms: 500, prompt_tokens: 10, completion_tokens: 5, spend: 0.001, status: "success" },
  ],
};

it("lists traces with filters", async () => {
  const { calls } = mockFetch({
    "GET /api/admin/traces": () => ({
      json: {
        items: [{ trace_id: "t1", root_span: "agent.message", service: "agent", started_at: "2026-10-25T10:00:00Z", duration_ms: 1000, status: "error", user_id: "u", user_email: "a@x.com", outcome: "failed", span_count: 4 }],
        limit: 50, offset: 0,
      },
    }),
  });
  const user = userEvent.setup();
  renderAt(<TracesPage />);
  expect(await screen.findByText("a@x.com")).toBeInTheDocument();
  expect(screen.getByText("error", { selector: "span" })).toHaveClass("danger");
  await user.selectOptions(screen.getByLabelText("Root"), "ingest.job");
  await user.click(screen.getByText("Apply"));
  await waitFor(() => expect(calls.length).toBe(2));
});

it("builds waterfall rows with nesting and llm calls", () => {
  const { rows, total } = buildRows(trace);
  expect(rows.map((r) => [r.label, r.depth])).toEqual([["agent.message", 0], ["brain.search", 1], ["LLM gpt-x", 1]]);
  expect(total).toBe(1000);
});

it("renders the detail waterfall", async () => {
  mockFetch({ "GET /api/admin/traces/t1": () => ({ json: trace }) });
  renderAt(<TraceDetailPage />, { path: "/traces/:traceId", route: "/traces/t1" });
  expect(await screen.findByText("brain.search")).toBeInTheDocument();
  expect(screen.getByText("LLM gpt-x")).toBeInTheDocument();
  expect(screen.getAllByTestId("wf-row")).toHaveLength(3);
});

it("shows 404", async () => {
  mockFetch({ "GET /api/admin/traces/zz": () => ({ status: 404, json: { detail: "trace not found" } }) });
  renderAt(<TraceDetailPage />, { path: "/traces/:traceId", route: "/traces/zz" });
  expect(await screen.findByText("trace not found")).toBeInTheDocument();
});

it("formats durations readably", () => {
  expect(formatMs(47.11126600159332)).toBe("47.1 ms");
  expect(formatMs(116.0014939978829)).toBe("116 ms");
  expect(formatMs(1240)).toBe("1.24 s");
});
