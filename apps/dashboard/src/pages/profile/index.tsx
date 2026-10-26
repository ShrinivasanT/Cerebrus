import { useQuery } from "@tanstack/react-query";

import { api, errorMessage } from "../../api/client";
import type { MyAccessOut } from "../../api/types";
import { useAuth } from "../../auth";
import { Avatar, Loading, PageHeader } from "../../components/ui";

const SOURCE_LABELS: Record<string, string> = {
  google_drive: "Company Drive",
  google_drive_users: "People's own Drives",
};
const ACCESS: Record<string, { label: string; tone: string }> = {
  write: { label: "Read & write", tone: "ok" },
  read: { label: "Read only", tone: "info" },
  none: { label: "No access", tone: "danger" },
};

export default function ProfilePage() {
  const { user } = useAuth();
  const access = useQuery({ queryKey: ["me", "access"], queryFn: () => api<MyAccessOut>("/me/access") });
  const a = access.data;
  return (
    <div className="stack loose">
      <PageHeader eyebrow="Workspace" title="Profile" lead="Your account and what the company brain lets you see. Only an admin can change this." />
      {access.error ? <p className="error" role="alert">{errorMessage(access.error)}</p> : null}
      <div className="grid-2">
        <section className="card stack" aria-label="Account">
          <div className="profile-head">
            <Avatar name={user?.name} email={user?.email} large />
            <div>
              <h2 style={{ fontSize: 18 }}>{user?.name || user?.email}</h2>
              <div className="muted">{user?.email}</div>
            </div>
          </div>
          <dl className="kv">
            <dt>Status</dt>
            <dd>
              <span className="badge ok">{user?.status}</span>
            </dd>
            <dt>Sign-in</dt>
            <dd>{user?.auth_provider === "google" ? "Google" : "Email and password"}</dd>
            <dt>Member since</dt>
            <dd>{user ? new Date(user.created_at).toLocaleDateString() : "–"}</dd>
          </dl>
        </section>
        <section className="card stack" aria-label="Roles">
          <h2>Roles & departments</h2>
          {access.isPending ? <Loading /> : null}
          {a ? (
            <dl className="kv">
              <dt>Roles</dt>
              <dd className="row">
                {a.roles.length ? a.roles.map((r) => <span key={r} className="chip">{r}</span>) : <span className="muted">None</span>}
              </dd>
              <dt>Departments</dt>
              <dd className="row">
                {a.departments.length ? (
                  a.departments.map((d) => <span key={d} className="chip">{d}</span>)
                ) : (
                  <span className="muted">None</span>
                )}
              </dd>
            </dl>
          ) : null}
        </section>
      </div>
      <div className="grid-2">
        <section className="card stack" aria-label="Document levels">
          <div>
            <h2>Documents you can find</h2>
            <div className="muted" style={{ fontSize: 13 }}>The highest classification level per source, from your admin's policies.</div>
          </div>
          {a && Object.keys(a.levels).length === 0 ? <p className="muted">No document policies apply to you yet.</p> : null}
          {a && Object.keys(a.levels).length > 0 ? (
            <table>
              <thead>
                <tr>
                  <th>Source</th>
                  <th>Up to level</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(a.levels).map(([source, level]) => (
                  <tr key={source}>
                    <td>{SOURCE_LABELS[source] ?? source}</td>
                    <td>
                      <span className="badge accent">{level}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
        </section>
        <section className="card stack" aria-label="Tools">
          <div>
            <h2>Tools you can use</h2>
            <div className="muted" style={{ fontSize: 13 }}>Writes always ask for your approval before they run.</div>
          </div>
          {a && a.toolkits.length === 0 ? <p className="muted">No tools are enabled.</p> : null}
          {a && a.toolkits.length > 0 ? (
            <table>
              <thead>
                <tr>
                  <th>Toolkit</th>
                  <th>Account</th>
                  <th>Access</th>
                </tr>
              </thead>
              <tbody>
                {a.toolkits.map((t) => (
                  <tr key={t.toolkit}>
                    <td>{t.label}</td>
                    <td className="muted">{t.level === "org" ? "Shared company account" : "Your own"}</td>
                    <td>
                      <span className={`badge ${ACCESS[t.access]?.tone ?? ""}`}>{ACCESS[t.access]?.label ?? t.access}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
        </section>
      </div>
    </div>
  );
}
