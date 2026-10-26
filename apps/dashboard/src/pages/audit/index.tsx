import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, errorMessage } from "../../api/client";
import "../../components/components.css";
import { PageHeader } from "../../components/ui";

interface AuditEntry {
  id: string;
  actor_user_id: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}
interface AuditPage {
  items: AuditEntry[];
  limit: number;
  offset: number;
}

const LIMIT = 50;
const EMPTY = { action: "", target_type: "", target_id: "", actor_user_id: "", since: "", until: "" };

export default function AuditPage() {
  const [draft, setDraft] = useState(EMPTY);
  const [applied, setApplied] = useState(EMPTY);
  const q = useInfiniteQuery({
    queryKey: ["audit", applied],
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      api<AuditPage>("/admin/audit", {
        query: {
          ...applied,
          since: applied.since ? `${applied.since}T00:00:00Z` : undefined,
          until: applied.until ? `${applied.until}T23:59:59Z` : undefined,
          limit: LIMIT,
          offset: pageParam,
        },
      }),
    getNextPageParam: (last) => (last.items.length >= LIMIT ? last.offset + LIMIT : undefined),
  });
  const rows = q.data?.pages.flatMap((p) => p.items) ?? [];
  const set = (k: keyof typeof EMPTY) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setDraft({ ...draft, [k]: e.target.value });

  return (
    <div className="stack">
      <PageHeader eyebrow="Insights" title="Audit log" lead="Every admin and security-relevant action, newest first." />
      <form
        className="filters"
        onSubmit={(e) => {
          e.preventDefault();
          setApplied(draft);
        }}
      >
        <label>
          Action
          <input value={draft.action} onChange={set("action")} placeholder="source.sync" />
        </label>
        <label>
          Target type
          <input value={draft.target_type} onChange={set("target_type")} />
        </label>
        <label>
          Target id
          <input value={draft.target_id} onChange={set("target_id")} />
        </label>
        <label>
          Actor id
          <input value={draft.actor_user_id} onChange={set("actor_user_id")} />
        </label>
        <label>
          From
          <input type="date" value={draft.since} onChange={set("since")} />
        </label>
        <label>
          To
          <input type="date" value={draft.until} onChange={set("until")} />
        </label>
        <button type="submit" className="primary">
          Apply
        </button>
        <button
          type="button"
          onClick={() => {
            setDraft(EMPTY);
            setApplied(EMPTY);
          }}
        >
          Clear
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
            <th>When</th>
            <th>Action</th>
            <th>Target</th>
            <th>Actor</th>
            <th>Details</th>
          </tr>
        </thead>
        <tbody>
          {q.isPending ? (
            <tr>
              <td colSpan={5} className="muted">
                Loading…
              </td>
            </tr>
          ) : null}
          {q.data && rows.length === 0 ? (
            <tr>
              <td colSpan={5} className="muted">
                No entries.
              </td>
            </tr>
          ) : null}
          {rows.map((r) => (
            <tr key={r.id}>
              <td>{new Date(r.created_at).toLocaleString()}</td>
              <td>{r.action}</td>
              <td>
                {r.target_type ?? "-"} {r.target_id ? <span className="muted">{r.target_id}</span> : null}
              </td>
              <td className="muted">{r.actor_user_id ?? "system"}</td>
              <td>
                {Object.keys(r.metadata).length > 0 ? (
                  <details>
                    <summary>view</summary>
                    <pre className="meta">{JSON.stringify(r.metadata, null, 2)}</pre>
                  </details>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {q.hasNextPage ? (
        <div>
          <button type="button" onClick={() => void q.fetchNextPage()} disabled={q.isFetchingNextPage}>
            {q.isFetchingNextPage ? "Loading…" : "Load more"}
          </button>
        </div>
      ) : null}
    </div>
  );
}
