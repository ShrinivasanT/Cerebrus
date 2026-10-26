import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { api } from "../../api/client";
import { ConfirmButton, ErrorText, useDepartments, useRoles } from "../users/shared";
import { ScopeSelects } from "../users/scope";
import { PageHeader } from "../../components/ui";

export const TOOLKITS = ["gmail", "googlecalendar", "github"] as const;
type Access = "read" | "write";

interface ToolPolicyOut {
  id: string;
  toolkit: string;
  role_id: string | null;
  department_id: string | null;
  access: Access;
}

export default function ToolPoliciesPage() {
  const qc = useQueryClient();
  const policies = useQuery({
    queryKey: ["tool-policies"],
    queryFn: () => api<ToolPolicyOut[]>("/admin/tool-policies"),
  });
  const roles = useRoles();
  const departments = useDepartments();
  const [toolkit, setToolkit] = useState<string>(TOOLKITS[0]);
  const [roleId, setRoleId] = useState("");
  const [departmentId, setDepartmentId] = useState("");
  const [access, setAccess] = useState<Access>("read");

  const refresh = () => qc.invalidateQueries({ queryKey: ["tool-policies"] });
  const create = useMutation({
    mutationFn: () =>
      api<ToolPolicyOut>("/admin/tool-policies", {
        method: "POST",
        body: { toolkit, role_id: roleId || null, department_id: departmentId || null, access },
      }),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: (id: string) => api<void>(`/admin/tool-policies/${id}`, { method: "DELETE" }),
    onSuccess: refresh,
  });
  const roleName = (id: string | null) => (id ? (roles.data?.find((r) => r.id === id)?.name ?? id) : "Any");
  const deptName = (id: string | null) => (id ? (departments.data?.find((d) => d.id === id)?.name ?? id) : "Any");

  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }
  return (
    <div className="stack">
      <PageHeader eyebrow="People & access" title="Tool policies" lead="Who may use each toolkit, read-only or with writes." />
      <p className="muted">
        A toolkit with no rules is available to every active user. Once a toolkit has any rule, only
        users matching a rule can use it (read or write).
      </p>
      <form className="row" onSubmit={submit} aria-label="Create tool policy">
        <label>
          Toolkit
          <select value={toolkit} onChange={(e) => setToolkit(e.target.value)}>
            {TOOLKITS.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
        </label>
        <ScopeSelects
          roles={roles.data ?? []}
          departments={departments.data ?? []}
          roleId={roleId}
          departmentId={departmentId}
          onRole={setRoleId}
          onDepartment={setDepartmentId}
        />
        <label>
          Access
          <select value={access} onChange={(e) => setAccess(e.target.value as Access)}>
            <option value="read">read</option>
            <option value="write">write</option>
          </select>
        </label>
        <button type="submit" className="primary" disabled={create.isPending}>
          Add tool policy
        </button>
      </form>
      <ErrorText error={create.error ?? policies.error ?? remove.error} />
      <table>
        <thead>
          <tr>
            <th>Toolkit</th>
            <th>Role</th>
            <th>Department</th>
            <th>Access</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {policies.data?.map((p) => (
            <tr key={p.id}>
              <td>{p.toolkit}</td>
              <td>{roleName(p.role_id)}</td>
              <td>{deptName(p.department_id)}</td>
              <td>{p.access}</td>
              <td>
                <ConfirmButton
                  label="Delete"
                  prompt={`Delete the ${p.toolkit} rule?`}
                  confirmLabel="Yes, delete"
                  disabled={remove.isPending}
                  onConfirm={() => remove.mutate(p.id)}
                />
              </td>
            </tr>
          ))}
          {policies.data?.length === 0 && (
            <tr>
              <td colSpan={5} className="muted">
                No rules yet: every toolkit is open to all active users.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
