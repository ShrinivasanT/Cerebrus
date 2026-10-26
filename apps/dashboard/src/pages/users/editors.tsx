import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { api } from "../../api/client";
import type { UserOut } from "../../api/types";
import { ErrorText, useDepartments, useRoles } from "./shared";

function NameChecklist({
  legend,
  options,
  value,
  onChange,
}: {
  legend: string;
  options: string[];
  value: string[];
  onChange: (next: string[]) => void;
}) {
  return (
    <fieldset>
      <legend>{legend}</legend>
      {options.length === 0 && <p className="muted">None defined yet.</p>}
      <div className="row">
        {options.map((name) => (
          <label key={name} style={{ flexDirection: "row", alignItems: "center" }}>
            <input
              type="checkbox"
              checked={value.includes(name)}
              onChange={(e) =>
                onChange(e.target.checked ? [...value, name] : value.filter((v) => v !== name))
              }
            />
            {name}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

function MembershipEditor({
  user,
  kind,
}: {
  user: UserOut;
  kind: "roles" | "departments";
}) {
  const qc = useQueryClient();
  const roles = useRoles();
  const departments = useDepartments();
  const options = (kind === "roles" ? roles.data : departments.data)?.map((o) => o.name) ?? [];
  const current = kind === "roles" ? user.roles : user.departments;
  const [selected, setSelected] = useState<string[]>(current);
  const save = useMutation({
    mutationFn: () => api<UserOut>(`/admin/users/${user.id}/${kind}`, { method: "PUT", body: { [kind]: selected } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["users"] }),
  });
  const label = kind === "roles" ? "Roles" : "Departments";
  function submit(event: FormEvent) {
    event.preventDefault();
    save.mutate();
  }
  return (
    <form className="card stack" onSubmit={submit} aria-label={`${label} editor`}>
      <NameChecklist legend={label} options={options} value={selected} onChange={setSelected} />
      <ErrorText error={roles.error ?? departments.error ?? save.error} />
      <div className="row">
        <button type="submit" className="primary" disabled={save.isPending}>
          Save {label.toLowerCase()}
        </button>
        {save.isSuccess && <span role="status">Saved</span>}
      </div>
    </form>
  );
}

export const RolesEditor = ({ user }: { user: UserOut }) => <MembershipEditor user={user} kind="roles" />;
export const DepartmentsEditor = ({ user }: { user: UserOut }) => (
  <MembershipEditor user={user} kind="departments" />
);

/** Password reset for password users (PUT /admin/users/{id}/password). */
export function ResetPassword({ user }: { user: UserOut }) {
  const [password, setPassword] = useState("");
  const reset = useMutation({
    mutationFn: () => api<void>(`/admin/users/${user.id}/password`, { method: "PUT", body: { password } }),
    onSuccess: () => setPassword(""),
  });
  if (user.auth_provider !== "password") {
    return <p className="muted">This user signs in with Google; there is no password to reset.</p>;
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    reset.mutate();
  }
  return (
    <form className="card stack" onSubmit={submit} aria-label="Reset password">
      <label>
        New password
        <input
          type="password"
          autoComplete="new-password"
          required
          minLength={12}
          maxLength={1024}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        <span className="muted">At least 12 characters. The user is signed out everywhere.</span>
      </label>
      <ErrorText error={reset.error} />
      <div className="row">
        <button type="submit" disabled={reset.isPending}>
          Reset password
        </button>
        {reset.isSuccess && <span role="status">Password reset</span>}
      </div>
    </form>
  );
}
