import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";

import { api, errorMessage } from "../../api/client";
import { Empty, PageHeader } from "../../components/ui";
import { formatMs } from "./TraceDetail";
import "../../components/components.css";

export interface TraceSummary {
  trace_id: string;
  root_span: string;
  service: string;
  started_at: string;
  duration_ms: number | null;
  status: string;
  user_id: string | null;
  user_email: string | null;
  outcome: string | null;
  span_count: number;
}
interface TracePage {
  items: TraceSummary[];
  limit: number;
  offset: number;
}

const LIMIT = 50;
const EMPTY = { root: "", status: "", user_id: "", since: "", until: "" };

/** ``mine``: the user's own traces (/me/traces): no user column or filter, no ingestion roots. */
export default function TracesPage({ mine = false }: { mine?: boolean }) {
  const [params] = useSearchParams();
  // The Users page links here with ?user_id= for one person's traces.
  const initial = { ...EMPTY, user_id: mine ? "" : (params.get("user_id") ?? "") };
  const [draft, setDraft] = useState(initial);
  const [applied, setApplied] = useState(initial);
  const [offset, setOffset] = useState(0);
  const base = mine ? "/my-traces" : "/traces";
  const q = useQuery({
    queryKey: [mine ? "my-traces" : "traces", applied, offset],
    queryFn: () =>
      api<TracePage>(mine ? "/me/traces" : "/admin/traces", {
        query: {
          ...applied,
          user_id: mine ? undefined : applied.user_id,
          since: applied.since ? `${applied.since}T00:00:00Z` : undefined,
          until: applied.until ? `${applied.until}T23:59:59Z` : undefined,
          limit: LIMIT,
          offset,
        },
      }),
  });
  const items = q.data?.items ?? [];
  const field = (k: keyof typeof EMPTY) => ({
    value: draft[k],
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
      setDraft({ ...draft, [k]: e.target.value }),
  });

  const cols = mine ? 6 : 7;
  return (
    <div className="stack">
      <PageHeader
        eyebrow={mine ? "Workspace" : "Insights"}
        title={mine ? "My traces" : "Traces"}
        lead={
          mine
            ? "Every message you sent the bot, step by step: search, tools and LLM calls, with timings."
            : "Request traces across the agent, search and ingestion."
        }
      />
      <form
        className="filters"
        onSubmit={(e) => {
          e.preventDefault();
          setOffset(0);
          setApplied(draft);
        }}
      >
        <label>
          Root
          <select {...field("root")}>
            <option value="">any</option>
            <option value="agent.message">agent.message</option>
            <option value="agent.callback">agent.callback</option>
            {mine ? null : <option value="ingest.job">ingest.job</option>}
          </select>
        </label>
        <label>
          Status
          <select {...field("status")}>
            <option value="">any</option>
            <option value="ok">ok</option>
            <option value="error">error</option>
          </select>
        </label>
        {mine ? null : (
          <label>
            User id
            <input {...field("user_id")} />
          </label>
        )}
        <label>
          From
          <input type="date" {...field("since")} />
        </label>
        <label>
          To
          <input type="date" {...field("until")} />
        </label>
        <button type="submit" className="primary">
          Apply
        </button>
      </form>
      {q.error ? (
        <p className="error" role="alert">
          {errorMessage(q.error)}
        </p>
      ) : null}
      <table>
        <thead>
          <tr>
            <th>Started</th>
            <th>Root</th>
            <th>Service</th>
            {mine ? null : <th>User</th>}
            <th>Duration</th>
            <th>Spans</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {q.isPending ? (
            <tr>
              <td colSpan={cols} className="muted">
                Loading…
              </td>
            </tr>
          ) : null}
          {q.data && items.length === 0 ? (
            <tr>
              <td colSpan={cols}>
                <Empty icon="activity" title="No traces">
                  {mine ? "Message the bot and your conversation shows up here." : "Nothing matches these filters."}
                </Empty>
              </td>
            </tr>
          ) : null}
          {items.map((t) => (
            <tr key={t.trace_id}>
              <td>
                <Link to={`${base}/${t.trace_id}`}>{new Date(t.started_at).toLocaleString()}</Link>
              </td>
              <td>
                {t.root_span}
                {t.outcome ? <span className="muted"> ({t.outcome})</span> : null}
              </td>
              <td>{t.service}</td>
              {mine ? null : <td>{t.user_email ?? t.user_id ?? "-"}</td>}
              <td>{t.duration_ms === null ? "-" : formatMs(t.duration_ms)}</td>
              <td>{t.span_count}</td>
              <td>
                <span className={`badge ${t.status === "ok" ? "ok" : "danger"}`}>{t.status}</span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="row pager">
        <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LIMIT))}>
          Previous
        </button>
        <button type="button" disabled={items.length < LIMIT} onClick={() => setOffset(offset + LIMIT)}>
          Next
        </button>
      </div>
    </div>
  );
}
