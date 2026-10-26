import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, errorMessage } from "../../api/client";
import "../../components/components.css";

export interface SourceOut {
  id: string;
  type: string;
  name: string;
  config: Record<string, unknown>;
  enabled: boolean;
  created_at: string;
  document_counts?: Record<string, number>;
  sync: {
    last_backfill_at: string | null;
    last_reconcile_at: string | null;
    documents_indexed: number;
    documents_failed: number;
    last_error: string | null;
  } | null;
}

const SOURCE_TYPES = ["google_drive", "fake"];

function CreateSource({ onCreated }: { onCreated: () => void }) {
  const [type, setType] = useState(SOURCE_TYPES[0]!);
  const [name, setName] = useState("");
  const [config, setConfig] = useState("{}");
  const [enabled, setEnabled] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const create = useMutation({
    mutationFn: (body: unknown) => api<SourceOut>("/admin/sources", { method: "POST", body }),
    onSuccess: () => {
      setName("");
      setConfig("{}");
      setEnabled(false);
      onCreated();
    },
  });
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    let parsed: unknown;
    try {
      parsed = JSON.parse(config || "{}");
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error();
    } catch {
      setLocalError("Config must be a JSON object");
      return;
    }
    setLocalError(null);
    create.mutate({ type, name, config: parsed, enabled });
  };
  const err = localError ?? (create.error ? errorMessage(create.error) : null);
  return (
    <form className="stack" onSubmit={submit} aria-label="Create source">
      <h3>Add a source</h3>
      <div className="row">
        <label>
          Type
          <select value={type} onChange={(e) => setType(e.target.value)}>
            {SOURCE_TYPES.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        </label>
        <label>
          Name
          <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={200} />
        </label>
        <label className="choice">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          Enable now (starts a backfill)
        </label>
      </div>
      <label>
        Config (JSON)
        <textarea value={config} onChange={(e) => setConfig(e.target.value)} rows={4} spellCheck={false} />
      </label>
      {err ? (
        <p className="error" role="alert">
          {err}
        </p>
      ) : null}
      <div>
        <button type="submit" className="primary" disabled={create.isPending || !name.trim()}>
          Create source
        </button>
      </div>
    </form>
  );
}

export function Sources() {
  const qc = useQueryClient();
  const [notice, setNotice] = useState<string | null>(null);
  const q = useQuery({ queryKey: ["sources"], queryFn: () => api<SourceOut[]>("/admin/sources") });
  const reload = () => void qc.invalidateQueries({ queryKey: ["sources"] });

  const toggle = useMutation({
    mutationFn: (s: SourceOut) =>
      api<SourceOut>(`/admin/sources/${s.id}`, { method: "PATCH", body: { enabled: !s.enabled } }),
    onSuccess: reload,
  });
  const trigger = useMutation({
    mutationFn: ({ s, what }: { s: SourceOut; what: "sync" | "reconcile" }) =>
      api<{ queued: string }>(`/admin/sources/${s.id}/${what}`, { method: "POST" }).then((r) => ({
        r,
        s,
      })),
    onSuccess: ({ r, s }) => setNotice(`Queued ${r.queued} for ${s.name}`),
  });
  const error = q.error ?? toggle.error ?? trigger.error;

  return (
    <section className="card stack" aria-label="Sources">
      <h2>Sources</h2>
      {error ? (
        <p className="error" role="alert">
          {errorMessage(error)}
        </p>
      ) : null}
      {notice ? <p role="status">{notice}</p> : null}
      <table>
        <thead>
          <tr>
            <th>Name</th>
            <th>Type</th>
            <th>Enabled</th>
            <th>Documents</th>
            <th>Last sync</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {q.data?.length === 0 ? (
            <tr>
              <td colSpan={6} className="muted">
                No sources yet.
              </td>
            </tr>
          ) : null}
          {q.data?.map((s) => (
            <tr key={s.id}>
              <td>{s.name}</td>
              <td>{s.type}</td>
              <td>
                <label className="choice">
                  <input
                    type="checkbox"
                    role="switch"
                    aria-label={`Enable ${s.name}`}
                    checked={s.enabled}
                    disabled={toggle.isPending}
                    onChange={() => toggle.mutate(s)}
                  />
                </label>
              </td>
              <td>
                {Object.entries(s.document_counts ?? {}).map(([status, n]) => (
                  <span key={status} className={`badge ${status === "failed" ? "danger" : ""}`}>
                    {status}: {n}
                  </span>
                ))}
                {s.sync && s.sync.documents_failed > 0 ? (
                  <span className="error"> {s.sync.documents_failed} failed</span>
                ) : null}
              </td>
              <td className="muted">
                {s.sync?.last_backfill_at ? new Date(s.sync.last_backfill_at).toLocaleString() : "never"}
                {s.sync?.last_error ? <div className="error">{s.sync.last_error}</div> : null}
              </td>
              <td>
                <div className="row">
                  <button type="button" onClick={() => trigger.mutate({ s, what: "sync" })}>
                    Sync
                  </button>
                  <button type="button" onClick={() => trigger.mutate({ s, what: "reconcile" })}>
                    Reconcile
                  </button>
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <CreateSource onCreated={reload} />
    </section>
  );
}
