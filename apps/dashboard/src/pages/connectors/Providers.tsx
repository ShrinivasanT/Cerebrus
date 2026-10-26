/** Admin "Providers" card (Phase 7): turn each provider on or off, connect the shared org account
 * for org-level ones (GitHub), and switch on personal Drive connections. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, errorMessage } from "../../api/client";
import { Icon } from "../../components/Icon";
import { Loading, ProviderLogo } from "../../components/ui";

export interface ProviderAdmin {
  id: string;
  label: string;
  description: string;
  level: "user" | "org";
  kind: "drive" | "composio";
  enabled: boolean;
  org_status: "connected" | "not_connected" | "unavailable" | null;
  connected_users: number | null;
}
export interface ProvidersAdmin {
  providers: ProviderAdmin[];
  drive_mode: string;
  user_drive_enabled: boolean;
  drive_redirect_uri: string;
}

const KEY = ["admin", "providers"];

export function ProvidersCard() {
  const qc = useQueryClient();
  const [copied, setCopied] = useState(false);
  const q = useQuery({ queryKey: KEY, queryFn: () => api<ProvidersAdmin>("/admin/providers") });
  const done = () => void qc.invalidateQueries({ queryKey: KEY });
  const setEnabled = useMutation({
    mutationFn: (ids: string[]) => api("/admin/settings/providers.enabled", { method: "PUT", body: { value: ids } }),
    onSuccess: done,
  });
  const setDrive = useMutation({
    mutationFn: (on: boolean) =>
      api("/admin/settings/drive.user_connect_enabled", { method: "PUT", body: { value: on } }),
    onSuccess: done,
  });
  const org = useMutation({
    mutationFn: async ({ id, connect }: { id: string; connect: boolean }): Promise<string | null> => {
      if (!connect) {
        await api<void>(`/admin/org-connections/${id}`, { method: "DELETE" });
        return null;
      }
      const out = await api<{ redirect_url: string | null }>(`/admin/org-connections/${id}`, { method: "POST" });
      return out.redirect_url;
    },
    onSuccess: (url) => {
      if (url) window.location.assign(url);
      else done();
    },
  });
  const data = q.data;
  const enabledIds = data?.providers.filter((p) => p.enabled).map((p) => p.id) ?? [];
  const busy = setEnabled.isPending || setDrive.isPending || org.isPending;
  const error = q.error ?? setEnabled.error ?? setDrive.error ?? org.error;

  return (
    <section className="card stack" aria-label="Providers">
      <div className="card-head">
        <div>
          <h2>Providers</h2>
          <div className="sub">
            User-level providers use each person's own account. Org-level ones use one shared account you connect
            here; tool policies decide who may use it.
          </div>
        </div>
      </div>
      {q.isPending ? <Loading /> : null}
      {error ? <p className="error" role="alert">{errorMessage(error)}</p> : null}
      <div className="conn-list">
        {data?.providers.map((p) => (
          <div key={p.id} className="conn">
            <ProviderLogo id={p.id} />
            <div className="conn-body">
              <div className="title">
                {p.label}
                <span className={`badge plain ${p.level === "org" ? "accent" : "info"}`}>
                  {p.level === "org" ? "Org-level" : "User-level"}
                </span>
                {p.level === "org" && p.enabled ? (
                  <span className={`badge ${p.org_status === "connected" ? "ok" : p.org_status === "unavailable" ? "plain" : "warn"}`}>
                    {p.org_status === "connected"
                      ? "Shared account connected"
                      : p.org_status === "unavailable"
                        ? "Agent unavailable"
                        : "Not connected"}
                  </span>
                ) : null}
                {p.kind === "drive" && p.connected_users !== null ? (
                  <span className="chip">{p.connected_users} connected</span>
                ) : null}
              </div>
              <div className="desc">{p.description}</div>
            </div>
            <div className="conn-actions">
              {p.level === "org" && p.enabled ? (
                p.org_status === "connected" ? (
                  <button type="button" className="danger sm" disabled={busy} onClick={() => org.mutate({ id: p.id, connect: false })}>
                    Disconnect
                  </button>
                ) : (
                  <button
                    type="button"
                    className="primary sm"
                    disabled={busy || p.org_status === "unavailable"}
                    onClick={() => org.mutate({ id: p.id, connect: true })}
                  >
                    Connect shared account
                  </button>
                )
              ) : null}
              <label className="choice" title={p.enabled ? "Turn off" : "Turn on"}>
                <input
                  type="checkbox"
                  checked={p.enabled}
                  disabled={busy}
                  aria-label={`Enable ${p.label}`}
                  onChange={(e) =>
                    setEnabled.mutate(e.target.checked ? [...enabledIds, p.id] : enabledIds.filter((id) => id !== p.id))
                  }
                />
                {p.enabled ? "On" : "Off"}
              </label>
            </div>
          </div>
        ))}
      </div>
      {data ? (
        <div className="setting">
          <div className="setting-head">
            <span className="setting-label">Personal Google Drive connections</span>
            <span className={`badge ${data.user_drive_enabled ? "ok" : ""}`}>{data.user_drive_enabled ? "On" : "Off"}</span>
            <span className="chip">mode: {data.drive_mode}</span>
          </div>
          <div className="setting-help">
            Each user can index their own Drive (read-only). The sharing on each file decides who can find it, and a file
            several people connect is stored once.{" "}
            {data.drive_mode === "fake"
              ? "In fake mode each demo persona gets the files shared with them directly."
              : "Register this redirect URI on the Google OAuth client first:"}
          </div>
          {data.drive_mode !== "fake" ? (
            <div className="row">
              <code className="kbd">{data.drive_redirect_uri}</code>
              <button
                type="button"
                className="sm"
                onClick={() =>
                  void navigator.clipboard?.writeText(data.drive_redirect_uri).then(() => {
                    setCopied(true);
                    window.setTimeout(() => setCopied(false), 1500);
                  })
                }
              >
                <Icon name={copied ? "check" : "copy"} size={14} /> {copied ? "Copied" : "Copy"}
              </button>
            </div>
          ) : null}
          <div className="setting-controls">
            <button
              type="button"
              className={data.user_drive_enabled ? "danger" : "primary"}
              disabled={busy}
              onClick={() => setDrive.mutate(!data.user_drive_enabled)}
            >
              {data.user_drive_enabled ? "Turn off" : "Turn on"}
            </button>
          </div>
        </div>
      ) : null}
    </section>
  );
}
