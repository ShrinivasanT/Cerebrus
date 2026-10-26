import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";

import { api, errorMessage } from "../../api/client";
import { Icon } from "../../components/Icon";
import "../../components/components.css";

export interface SpanOut {
  span_id: string;
  parent_id: string | null;
  span: string;
  service: string;
  started_at: string;
  duration_ms: number | null;
  status: string;
  user_id: string | null;
  attrs: Record<string, unknown>;
}
export interface LlmCall {
  request_id: string;
  key_alias: string | null;
  model_group: string | null;
  model: string | null;
  started_at: string;
  duration_ms: number | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  spend: number | null;
  status: string | null;
}
export interface TraceOut {
  trace_id: string;
  spans: SpanOut[];
  llm_calls: LlmCall[];
}

interface Row {
  id: string;
  label: string;
  note: string;
  depth: number;
  start: number;
  duration: number;
  status: string;
  llm: boolean;
}

const ms = (iso: string) => new Date(iso).getTime();

/** "850 ms", "12.3 ms", "1.24 s": readable durations (spans report fractional milliseconds). */
export function formatMs(value: number): string {
  if (value >= 1000) return `${(value / 1000).toFixed(2)} s`;
  if (value >= 100) return `${Math.round(value)} ms`;
  return `${value.toFixed(1)} ms`;
}

/** Flatten spans (depth-first by start time) and merge LLM calls by start time. */
export function buildRows(trace: TraceOut): { rows: Row[]; total: number } {
  const starts = [...trace.spans.map((s) => ms(s.started_at)), ...trace.llm_calls.map((c) => ms(c.started_at))];
  const t0 = starts.length ? Math.min(...starts) : 0;
  const ids = new Set(trace.spans.map((s) => s.span_id));
  const kids = new Map<string | null, SpanOut[]>();
  for (const s of trace.spans) {
    const parent = s.parent_id && ids.has(s.parent_id) ? s.parent_id : null;
    kids.set(parent, [...(kids.get(parent) ?? []), s]);
  }
  const rows: Row[] = [];
  const walk = (parent: string | null, depth: number) => {
    const list = (kids.get(parent) ?? []).slice().sort((a, b) => ms(a.started_at) - ms(b.started_at));
    for (const s of list) {
      rows.push({
        id: `s-${s.span_id}`,
        label: s.span,
        note: Object.entries(s.attrs)
          .map(([k, v]) => `${k}=${String(v)}`)
          .join(" "),
        depth,
        start: ms(s.started_at) - t0,
        duration: s.duration_ms ?? 0,
        status: s.status,
        llm: false,
      });
      walk(s.span_id, depth + 1);
    }
  };
  walk(null, 0);
  const llm: Row[] = trace.llm_calls.map((c) => ({
    id: `l-${c.request_id}`,
    label: `LLM ${c.model ?? c.model_group ?? ""}`.trim(),
    note: `${c.prompt_tokens ?? 0}+${c.completion_tokens ?? 0} tokens${c.spend !== null ? `, $${c.spend.toFixed(6)}` : ""}${c.key_alias ? `, ${c.key_alias}` : ""}`,
    depth: 1,
    start: ms(c.started_at) - t0,
    duration: c.duration_ms ?? 0,
    status: c.status ?? "ok",
    llm: true,
  }));
  const all = [...rows, ...llm];
  const total = Math.max(1, ...all.map((r) => r.start + r.duration));
  return { rows: all, total };
}

export default function TraceDetailPage({ mine = false }: { mine?: boolean }) {
  const { traceId = "" } = useParams();
  const q = useQuery({
    queryKey: [mine ? "my-trace" : "trace", traceId],
    queryFn: () => api<TraceOut>(`${mine ? "/me/traces" : "/admin/traces"}/${traceId}`),
  });
  const built = q.data ? buildRows(q.data) : null;
  const tokens = q.data?.llm_calls.reduce((n, c) => n + (c.prompt_tokens ?? 0) + (c.completion_tokens ?? 0), 0) ?? 0;
  const cost = q.data?.llm_calls.reduce((n, c) => n + (c.spend ?? 0), 0) ?? 0;

  return (
    <div className="stack">
      <p>
        <Link to={mine ? "/my-traces" : "/traces"} className="row" style={{ display: "inline-flex", gap: 6 }}>
          <Icon name="arrowLeft" size={14} /> Back to traces
        </Link>
      </p>
      <div className="page-head">
        <div>
          <div className="eyebrow">Trace</div>
          <h1>{q.data?.spans.find((s) => !s.parent_id)?.span ?? "Trace"}</h1>
          <p className="lead mono">{traceId}</p>
        </div>
        {built ? (
          <div className="actions">
            <span className="chip">{built.rows.length} steps</span>
            <span className="chip">{formatMs(built.total)}</span>
            {q.data?.llm_calls.length ? <span className="chip">{tokens.toLocaleString()} tokens</span> : null}
            {q.data?.llm_calls.length ? <span className="chip">${cost.toFixed(4)}</span> : null}
          </div>
        ) : null}
      </div>
      {q.error ? (
        <p className="error" role="alert">
          {errorMessage(q.error)}
        </p>
      ) : null}
      {q.isPending ? <p className="muted">Loading…</p> : null}
      {built ? (
        <section className="card" aria-label="Waterfall">
          {built.rows.length === 0 ? <p className="muted">No spans recorded.</p> : null}
          {built.rows.map((r) => (
            <div key={r.id} className="wf-row" data-testid="wf-row">
              <div style={{ paddingLeft: r.depth * 16 }}>
                <div>{r.label}</div>
                {r.note ? <div className="wf-attrs">{r.note}</div> : null}
              </div>
              <div className="wf-track">
                <div
                  className={`wf-bar${r.llm ? " llm" : ""}${r.status === "error" ? " error" : ""}`}
                  style={{
                    left: `${(r.start / built.total) * 100}%`,
                    width: `${Math.max(0.5, (r.duration / built.total) * 100)}%`,
                  }}
                />
              </div>
              <div className="muted">{formatMs(r.duration)}</div>
            </div>
          ))}
        </section>
      ) : null}
    </div>
  );
}
