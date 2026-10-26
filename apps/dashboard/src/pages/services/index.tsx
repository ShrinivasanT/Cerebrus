import { useQuery } from "@tanstack/react-query";

import { api, errorMessage } from "../../api/client";
import { PageHeader } from "../../components/ui";

export interface ServiceOut {
  service: string;
  current_revision: number | null;
  applied_revision: number | null;
  ok: boolean | null;
  error_code: string | null;
  reported_at: string | null;
  state: "applied" | "pending" | "error" | "never";
  healthy: boolean | null;
}

const STATE_CLASS: Record<ServiceOut["state"], string> = {
  applied: "ok",
  pending: "warn",
  error: "danger",
  never: "",
};

export default function ServicesPage() {
  const q = useQuery({
    queryKey: ["services"],
    queryFn: () => api<ServiceOut[]>("/admin/services"),
    refetchInterval: 10_000,
  });
  return (
    <div className="stack">
      <PageHeader eyebrow="System" title="Services" lead="Which configuration revision each service has applied." />
      <p className="muted">Applied config revision and health per service. Refreshes every 10 seconds.</p>
      {q.error ? (
        <p className="error" role="alert">
          {errorMessage(q.error)}
        </p>
      ) : null}
      <table>
        <thead>
          <tr>
            <th>Service</th>
            <th>Config</th>
            <th>Applied / current</th>
            <th>Health</th>
            <th>Last report</th>
          </tr>
        </thead>
        <tbody>
          {q.isPending ? (
            <tr>
              <td colSpan={5} className="muted">
                Loading…
              </td>
            </tr>
          ) : null}
          {q.data?.map((s) => (
            <tr key={s.service}>
              <td>{s.service}</td>
              <td>
                <span className={`badge ${STATE_CLASS[s.state]}`}>{s.state}</span>
                {s.error_code ? <span className="error"> {s.error_code}</span> : null}
              </td>
              <td>
                {s.applied_revision ?? "-"} / {s.current_revision ?? "-"}
              </td>
              <td>
                {s.healthy === null ? (
                  <span className="muted">n/a</span>
                ) : (
                  <span className={`badge ${s.healthy ? "ok" : "danger"}`}>{s.healthy ? "healthy" : "down"}</span>
                )}
              </td>
              <td className="muted">{s.reported_at ? new Date(s.reported_at).toLocaleString() : "-"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
