import { useMutation, useQueryClient } from "@tanstack/react-query";

import { api } from "../../api/client";
import type { UserOut } from "../../api/types";
import { ConfirmButton, ErrorText } from "./shared";

type Action = "approve" | "reject" | "disable" | "enable";

/** Status transition buttons for one user; the set depends on the current status. */
export function StatusActions({ user }: { user: UserOut }) {
  const qc = useQueryClient();
  const run = useMutation({
    mutationFn: (action: Action) => api<UserOut>(`/admin/users/${user.id}/${action}`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["users"] }),
  });
  const busy = run.isPending;
  return (
    <span className="row">
      {user.status === "pending" && (
        <>
          <button type="button" className="primary" disabled={busy} onClick={() => run.mutate("approve")}>
            Approve
          </button>
          <ConfirmButton
            label="Reject"
            prompt={`Reject ${user.email}?`}
            confirmLabel="Yes, reject"
            disabled={busy}
            onConfirm={() => run.mutate("reject")}
          />
        </>
      )}
      {user.status === "active" && (
        <ConfirmButton
          label="Disable"
          prompt={`Disable ${user.email}?`}
          confirmLabel="Yes, disable"
          disabled={busy}
          onConfirm={() => run.mutate("disable")}
        />
      )}
      {user.status === "disabled" && (
        <button type="button" disabled={busy} onClick={() => run.mutate("enable")}>
          Enable
        </button>
      )}
      <ErrorText error={run.error} />
    </span>
  );
}
