/** Small pieces shared by the people & access pages (track D1). */
import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { api, errorMessage } from "../../api/client";
import type { DepartmentOut, LevelOut, RoleOut } from "../../api/types";

export function ErrorText({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <p className="error" role="alert">
      {errorMessage(error)}
    </p>
  );
}

/** A button that asks "Are you sure?" inline before running a destructive action. */
export function ConfirmButton({
  label,
  prompt,
  confirmLabel = "Confirm",
  onConfirm,
  disabled,
}: {
  label: string;
  prompt: string;
  confirmLabel?: string;
  onConfirm: () => void;
  disabled?: boolean;
}) {
  const [asking, setAsking] = useState(false);
  if (!asking) {
    return (
      <button type="button" className="danger" disabled={disabled} onClick={() => setAsking(true)}>
        {label}
      </button>
    );
  }
  return (
    <span className="row" role="group" aria-label={prompt}>
      <span>{prompt}</span>
      <button
        type="button"
        className="danger"
        onClick={() => {
          setAsking(false);
          onConfirm();
        }}
      >
        {confirmLabel}
      </button>
      <button type="button" onClick={() => setAsking(false)}>
        Cancel
      </button>
    </span>
  );
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label>
      {label}
      {children}
    </label>
  );
}

export function useRoles() {
  return useQuery({ queryKey: ["roles"], queryFn: () => api<RoleOut[]>("/admin/roles") });
}
export function useDepartments() {
  return useQuery({
    queryKey: ["departments"],
    queryFn: () => api<DepartmentOut[]>("/admin/departments"),
  });
}
export function useLevels() {
  return useQuery({ queryKey: ["levels"], queryFn: () => api<LevelOut[]>("/admin/levels") });
}
