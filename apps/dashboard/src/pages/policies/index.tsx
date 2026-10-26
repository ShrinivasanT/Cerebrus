import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { api } from "../../api/client";
import { ConfirmButton, ErrorText, useDepartments, useLevels, useRoles } from "../users/shared";
import { ScopeSelects } from "../users/scope";
import { PageHeader } from "../../components/ui";

interface PolicyOut {
  id: string;
  source_type: string;
  role_id: string | null;
  department_id: string | null;
  max_level: string;
  effect: string;
}

export default function PoliciesPage() {
  const qc = useQueryClient();
  const policies = useQuery({ queryKey: ["policies"], queryFn: () => api<PolicyOut[]>("/admin/policies") });
  const roles = useRoles();
  const departments = useDepartments();
  const levels = useLevels();
  const [sourceType, setSourceType] = useState("");
  const [roleId, setRoleId] = useState("");
  const [departmentId, setDepartmentId] = useState("");
  const [maxLevel, setMaxLevel] = useState("");

  const refresh = () => qc.invalidateQueries({ queryKey: ["policies"] });
  const create = useMutation({
    mutationFn: () =>
      api<PolicyOut>("/admin/policies", {
        method: "POST",
        body: {
          source_type: sourceType.trim(),
          role_id: roleId || null,
          department_id: departmentId || null,
          max_level: maxLevel || levels.data?.[0]?.name,
        },
      }),
    onSuccess: async () => {
      setSourceType("");
      await refresh();
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => api<void>(`/admin/policies/${id}`, { method: "DELETE" }),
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
      <PageHeader eyebrow="People & access" title="Document policies" lead="Who may read which classification level, per source." />
      <p className="muted">
        Each policy lets people matching the role and department read documents of a source type up
        to a maximum level.
      </p>
      <form className="row" onSubmit={submit} aria-label="Create policy">
        <label>
          Source type
          <input required value={sourceType} onChange={(e) => setSourceType(e.target.value)} placeholder="google_drive" />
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
          Max level
          <select value={maxLevel || (levels.data?.[0]?.name ?? "")} onChange={(e) => setMaxLevel(e.target.value)}>
            {levels.data?.map((l) => (
              <option key={l.name} value={l.name}>
                {l.name}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" className="primary" disabled={create.isPending}>
          Add policy
        </button>
      </form>
      <ErrorText error={create.error ?? policies.error ?? remove.error} />
      <table>
        <thead>
          <tr>
            <th>Source type</th>
            <th>Role</th>
            <th>Department</th>
            <th>Max level</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {policies.data?.map((p) => (
            <tr key={p.id}>
              <td>{p.source_type}</td>
              <td>{roleName(p.role_id)}</td>
              <td>{deptName(p.department_id)}</td>
              <td>{p.max_level}</td>
              <td>
                <ConfirmButton
                  label="Delete"
                  prompt={`Delete the ${p.source_type} policy?`}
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
                No policies yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
