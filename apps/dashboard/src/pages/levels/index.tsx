import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { api } from "../../api/client";
import type { LevelOut } from "../../api/types";
import { ConfirmButton, ErrorText, useLevels } from "../users/shared";
import { PageHeader } from "../../components/ui";

export default function LevelsPage() {
  const qc = useQueryClient();
  const levels = useLevels();
  const [name, setName] = useState("");
  const [rank, setRank] = useState("");
  const refresh = () => qc.invalidateQueries({ queryKey: ["levels"] });
  const create = useMutation({
    mutationFn: () =>
      api<LevelOut>("/admin/levels", { method: "POST", body: { name: name.trim(), rank: Number(rank) } }),
    onSuccess: async () => {
      setName("");
      setRank("");
      await refresh();
    },
  });
  const remove = useMutation({
    mutationFn: (levelName: string) =>
      api<void>(`/admin/levels/${encodeURIComponent(levelName)}`, { method: "DELETE" }),
    onSuccess: refresh,
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }
  return (
    <div className="stack">
      <PageHeader eyebrow="People & access" title="Levels" lead="Classification levels, from most open to most restricted." />
      <p className="muted">Classification levels, from least to most sensitive (higher rank).</p>
      <form className="row" onSubmit={submit} aria-label="Create level">
        <label>
          Name
          <input
            required
            pattern="[a-z][a-z0-9_]{0,31}"
            title="Lowercase letters, digits and underscores, starting with a letter"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <label>
          Rank
          <input type="number" required min={0} value={rank} onChange={(e) => setRank(e.target.value)} />
        </label>
        <button type="submit" className="primary" disabled={create.isPending}>
          Add level
        </button>
      </form>
      <ErrorText error={create.error ?? levels.error ?? remove.error} />
      <table>
        <thead>
          <tr>
            <th>Name</th>
            <th>Rank</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {levels.data?.map((l) => (
            <tr key={l.name}>
              <td>{l.name}</td>
              <td>{l.rank}</td>
              <td>
                <ConfirmButton
                  label="Delete"
                  prompt={`Delete level ${l.name}?`}
                  confirmLabel="Yes, delete"
                  disabled={remove.isPending}
                  onConfirm={() => remove.mutate(l.name)}
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
