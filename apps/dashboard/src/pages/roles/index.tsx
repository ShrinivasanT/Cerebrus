import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { api } from "../../api/client";
import type { RoleOut } from "../../api/types";
import { ConfirmButton, ErrorText, useRoles } from "../users/shared";
import { PageHeader } from "../../components/ui";

function RoleRow({ role }: { role: RoleOut }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(role.name);
  const [description, setDescription] = useState(role.description ?? "");
  const done = () => qc.invalidateQueries({ queryKey: ["roles"] });
  const save = useMutation({
    mutationFn: () =>
      api<RoleOut>(`/admin/roles/${role.id}`, {
        method: "PUT",
        body: { name: name.trim(), description: description.trim() || null },
      }),
    onSuccess: async () => {
      setEditing(false);
      await done();
    },
  });
  const remove = useMutation({
    mutationFn: () => api<void>(`/admin/roles/${role.id}`, { method: "DELETE" }),
    onSuccess: done,
  });
  if (editing) {
    return (
      <tr>
        <td>
          <input aria-label={`Name of ${role.name}`} value={name} onChange={(e) => setName(e.target.value)} />
        </td>
        <td>
          <input
            aria-label={`Description of ${role.name}`}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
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
      <td>{role.name}</td>
      <td className="muted">{role.description ?? ""}</td>
      <td>
        <span className="row">
          <button type="button" onClick={() => setEditing(true)}>
            Edit
          </button>
          <ConfirmButton
            label="Delete"
            prompt={`Delete role ${role.name}?`}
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

export default function RolesPage() {
  const qc = useQueryClient();
  const roles = useRoles();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const create = useMutation({
    mutationFn: () =>
      api<RoleOut>("/admin/roles", {
        method: "POST",
        body: { name: name.trim(), description: description.trim() || null },
      }),
    onSuccess: async () => {
      setName("");
      setDescription("");
      await qc.invalidateQueries({ queryKey: ["roles"] });
    },
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }
  return (
    <div className="stack">
      <PageHeader eyebrow="People & access" title="Roles" lead="Roles grant document and tool access through policies." />
      <form className="row" onSubmit={submit} aria-label="Create role">
        <label>
          Name
          <input required maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label>
          Description
          <input maxLength={500} value={description} onChange={(e) => setDescription(e.target.value)} />
        </label>
        <button type="submit" className="primary" disabled={create.isPending}>
          Add role
        </button>
      </form>
      <ErrorText error={create.error ?? roles.error} />
      <table>
        <thead>
          <tr>
            <th>Name</th>
            <th>Description</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {roles.data?.map((r) => <RoleRow key={r.id} role={r} />)}
          {roles.data?.length === 0 && (
            <tr>
              <td colSpan={3} className="muted">
                No roles yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
