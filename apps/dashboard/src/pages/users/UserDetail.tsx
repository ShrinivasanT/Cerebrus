import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";

import { api } from "../../api/client";
import type { UserOut } from "../../api/types";
import { StatusActions } from "./actions";
import { DepartmentsEditor, ResetPassword, RolesEditor } from "./editors";
import { statusClass } from "./index";
import { ErrorText } from "./shared";

interface UserAccess {
  status: string;
  principals: string[];
  grants: { source_type: string; levels: string[] }[];
}

export default function UserDetailPage() {
  const { userId = "" } = useParams();
  const user = useQuery({ queryKey: ["users", userId], queryFn: () => api<UserOut>(`/admin/users/${userId}`) });
  const access = useQuery({
    queryKey: ["users", userId, "access"],
    queryFn: () => api<UserAccess>(`/admin/users/${userId}/access`),
  });

  if (user.isPending) return <p className="muted">Loading…</p>;
  if (user.isError) {
    return (
      <div className="stack">
        <ErrorText error={user.error} />
        <Link to="/users">Back to users</Link>
      </div>
    );
  }
  const u = user.data;
  return (
    <div className="stack">
      <Link to="/users">Back to users</Link>
      <h1>{u.email}</h1>
      <div className="row">
        <span className={`badge ${statusClass(u.status)}`}>{u.status}</span>
        <span className="muted">
          {u.name ? `${u.name} · ` : ""}
          {u.auth_provider === "google" ? "Google" : "Password"} sign-in
        </span>
        <StatusActions user={u} />
      </div>

      <h2>Effective access</h2>
      <section className="card stack" aria-label="Effective access">
        {access.isPending && <p className="muted">Loading…</p>}
        <ErrorText error={access.error} />
        {access.data && (
          <>
            <p>
              <strong>Principals:</strong> {access.data.principals.join(", ") || "none"}
            </p>
            {access.data.grants.length === 0 ? (
              <p className="muted">This user cannot read any documents.</p>
            ) : (
              <table>
                <thead>
                  <tr>
                    <th>Source type</th>
                    <th>Levels</th>
                  </tr>
                </thead>
                <tbody>
                  {access.data.grants.map((g) => (
                    <tr key={g.source_type}>
                      <td>{g.source_type}</td>
                      <td>{g.levels.join(", ")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </>
        )}
      </section>

      <h2>Roles and departments</h2>
      <RolesEditor key={`r-${u.roles.join(",")}`} user={u} />
      <DepartmentsEditor key={`d-${u.departments.join(",")}`} user={u} />

      <h2>Password</h2>
      <ResetPassword user={u} />
    </div>
  );
}
