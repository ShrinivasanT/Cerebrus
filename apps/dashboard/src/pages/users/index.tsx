import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";

import { api } from "../../api/client";
import { Icon } from "../../components/Icon";
import { PageHeader } from "../../components/ui";
import type { Page, UserOut, UserStatus } from "../../api/types";
import { StatusActions } from "./actions";
import { ErrorText } from "./shared";

const PAGE_SIZE = 25;

interface UserConnections {
  user_id: string;
  channels: string[];
  providers: string[] | null;
}
const SHORT: Record<string, string> = {
  telegram: "Telegram",
  google_drive: "Drive",
  gmail: "Gmail",
  googlecalendar: "Calendar",
};

export function statusClass(status: UserStatus): string {
  return status === "active" ? "ok" : status === "pending" ? "warn" : "danger";
}

export default function UsersPage() {
  const [status, setStatus] = useState<UserStatus | "">("");
  const [draft, setDraft] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const query = useQuery({
    queryKey: ["users", { status, q, offset }],
    queryFn: () =>
      api<Page<UserOut>>("/admin/users", {
        query: { status: status || undefined, q, limit: PAGE_SIZE, offset },
      }),
  });

  function search(event: FormEvent) {
    event.preventDefault();
    setQ(draft.trim());
    setOffset(0);
  }

  const data = query.data;
  const total = data?.total ?? 0;
  const ids = data?.items.map((u) => u.id).join(",") ?? "";
  const conns = useQuery({
    queryKey: ["user-connections", ids],
    queryFn: () => api<UserConnections[]>("/admin/user-connections", { query: { ids } }),
    enabled: ids.length > 0,
  });
  const connsBy = new Map(conns.data?.map((c) => [c.user_id, c]));
  return (
    <div className="stack">
      <PageHeader
        eyebrow="People & access"
        title="Users"
        lead="Approve new accounts, set roles and departments, and see what each person has connected."
      />
      <div className="row">
        <label>
          Status
          <select
            value={status}
            onChange={(e) => {
              setStatus(e.target.value as UserStatus | "");
              setOffset(0);
            }}
          >
            <option value="">All</option>
            <option value="pending">Pending</option>
            <option value="active">Active</option>
            <option value="disabled">Disabled</option>
          </select>
        </label>
        <form className="row" role="search" onSubmit={search}>
          <label>
            Search
            <input type="search" value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Email or name" />
          </label>
          <button type="submit">Search</button>
        </form>
      </div>
      <ErrorText error={query.error} />
      {query.isPending ? (
        <p className="muted">Loading…</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>User</th>
              <th>Status</th>
              <th>Roles</th>
              <th>Departments</th>
              <th>Connections</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {data?.items.map((u) => (
              <tr key={u.id}>
                <td>
                  <Link to={`/users/${u.id}`}>{u.email}</Link>
                  {u.name && <div className="muted">{u.name}</div>}
                </td>
                <td>
                  <span className={`badge ${statusClass(u.status)}`}>{u.status}</span>
                </td>
                <td>{u.roles.join(", ") || "-"}</td>
                <td>{u.departments.join(", ") || "-"}</td>
                <td>
                  <ConnectionsCell conns={connsBy.get(u.id)} />
                  <Link to={`/traces?user_id=${u.id}`} className="row muted" style={{ gap: 4, fontSize: 12.5 }}>
                    <Icon name="activity" size={13} /> Usage &amp; traces
                  </Link>
                </td>
                <td>
                  <StatusActions user={u} />
                </td>
              </tr>
            ))}
            {data?.items.length === 0 && (
              <tr>
                <td colSpan={6} className="muted">
                  No users found.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      )}
      <div className="row">
        <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
          Previous
        </button>
        <span className="muted">
          {total === 0 ? "0" : `${offset + 1}-${Math.min(offset + PAGE_SIZE, total)}`} of {total}
        </span>
        <button type="button" disabled={offset + PAGE_SIZE >= total} onClick={() => setOffset(offset + PAGE_SIZE)}>
          Next
        </button>
      </div>
    </div>
  );
}

function ConnectionsCell({ conns }: { conns: UserConnections | undefined }) {
  if (!conns) return <span className="muted">…</span>;
  const names = [...conns.channels, ...(conns.providers ?? [])];
  return (
    <div className="row" style={{ gap: 4, marginBottom: 4 }}>
      {names.length === 0 ? <span className="muted">None</span> : null}
      {names.map((n) => (
        <span key={n} className="chip" style={{ fontSize: 11.5, padding: "1px 8px" }}>
          {SHORT[n] ?? n}
        </span>
      ))}
      {conns.providers === null ? <span className="muted" title="The agent could not be asked">?</span> : null}
    </div>
  );
}
