import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { api } from "../../api/client";
import type { DepartmentOut } from "../../api/types";
import { ConfirmButton, ErrorText, useDepartments } from "../users/shared";
import { PageHeader } from "../../components/ui";

function DepartmentRow({ department }: { department: DepartmentOut }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(department.name);
  const done = () => qc.invalidateQueries({ queryKey: ["departments"] });
  const save = useMutation({
    mutationFn: () =>
      api<DepartmentOut>(`/admin/departments/${department.id}`, {
        method: "PUT",
        body: { name: name.trim() },
      }),
    onSuccess: async () => {
      setEditing(false);
      await done();
    },
  });
  const remove = useMutation({
    mutationFn: () => api<void>(`/admin/departments/${department.id}`, { method: "DELETE" }),
    onSuccess: done,
  });
  if (editing) {
    return (
      <tr>
        <td>
          <input
            aria-label={`Name of ${department.name}`}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </td>
        <td>
          <span className="row">
            <button type="button" className="primary" disabled={save.isPending || !name.trim()} onClick={() => save.mutate()}>
              Save
            </button>
            <button type="button" onClick={() => setEditing(false)}>
              Cancel
            </button>
            <ErrorText error={save.error} />
          </span>
        </td>
      </tr>
    );
  }
  return (
    <tr>
      <td>{department.name}</td>
      <td>
        <span className="row">
          <button type="button" onClick={() => setEditing(true)}>
            Edit
          </button>
          <ConfirmButton
            label="Delete"
            prompt={`Delete department ${department.name}?`}
            confirmLabel="Yes, delete"
            disabled={remove.isPending}
            onConfirm={() => remove.mutate()}
          />
          <ErrorText error={remove.error} />
        </span>
      </td>
    </tr>
  );
}

export default function DepartmentsPage() {
  const qc = useQueryClient();
  const departments = useDepartments();
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => api<DepartmentOut>("/admin/departments", { method: "POST", body: { name: name.trim() } }),
    onSuccess: async () => {
      setName("");
      await qc.invalidateQueries({ queryKey: ["departments"] });
    },
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }
  return (
    <div className="stack">
      <PageHeader eyebrow="People & access" title="Departments" lead="Groups of people that document and tool policies can target." />
      <form className="row" onSubmit={submit} aria-label="Create department">
        <label>
          Name
          <input required maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <button type="submit" className="primary" disabled={create.isPending}>
          Add department
        </button>
      </form>
      <ErrorText error={create.error ?? departments.error} />
      <table>
        <thead>
          <tr>
            <th>Name</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {departments.data?.map((d) => <DepartmentRow key={d.id} department={d} />)}
          {departments.data?.length === 0 && (
            <tr>
              <td colSpan={2} className="muted">
                No departments yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
