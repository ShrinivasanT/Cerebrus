import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, errorMessage } from "../../api/client";
import { BudgetBars, type Budget } from "../../components/charts/BudgetBars";
import { SpendChart, type DailyRow } from "../../components/charts/SpendChart";
import { PageHeader, StatTile } from "../../components/ui";
import "../../components/components.css";

interface Summary {
  days: number;
  spend: number;
  prompt_tokens: number;
  completion_tokens: number;
  requests: number;
  failed: number;
  by_service: { key_alias: string; spend: number; requests: number }[];
  by_model: { model_group: string; spend: number; requests: number }[];
}
interface UserUsage {
  user_id: string;
  email: string | null;
  spend: number;
  requests: number;
  tokens: number;
}

const DAY_OPTIONS = [7, 30, 90];
const iso = (d: Date) => d.toISOString().slice(0, 10);
const money = (n: number) => `$${n.toFixed(2)}`;

function range(days: number): { start: string; end: string } {
  const end = new Date();
  const start = new Date(end.getTime() - (days - 1) * 86_400_000);
  return { start: iso(start), end: iso(end) };
}


export default function UsagePage() {
  const [days, setDays] = useState(30);
  const [groupBy, setGroupBy] = useState<"service" | "model">("service");
  const { start, end } = range(days);

  const summary = useQuery({
    queryKey: ["usage", "summary", days],
    queryFn: () => api<Summary>("/admin/usage/summary", { query: { days } }),
  });
  const daily = useQuery({
    queryKey: ["usage", "daily", days, groupBy],
    queryFn: () => api<DailyRow[]>("/admin/usage/daily", { query: { start, end, group_by: groupBy } }),
  });
  const users = useQuery({
    queryKey: ["usage", "users", days],
    queryFn: () => api<UserUsage[]>("/admin/usage/users", { query: { start, end, limit: 10 } }),
  });
  const budgets = useQuery({
    queryKey: ["usage", "budgets"],
    queryFn: () => api<Budget[]>("/admin/usage/budgets"),
  });

  const s = summary.data;
  const firstError = summary.error ?? daily.error ?? users.error ?? budgets.error;

  return (
    <div className="stack">
      <div className="row">
        <div style={{ marginRight: "auto" }}>
          <PageHeader eyebrow="Insights" title="Usage & cost" lead="Org-wide LLM spend, tokens and budgets, including ingestion." />
        </div>
        <label>
          Period
          <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {DAY_OPTIONS.map((d) => (
              <option key={d} value={d}>
                Last {d} days
              </option>
            ))}
          </select>
        </label>
      </div>
      {firstError ? (
        <p className="error" role="alert">
          {errorMessage(firstError)}
        </p>
      ) : null}

      {s ? (
        <div className="grid-tiles">
          <StatTile label="Spend" value={money(s.spend)} icon="dollar" tone="c4" />
          <StatTile label="Requests" value={s.requests.toLocaleString()} icon="sparkles" tone="c1" />
          <StatTile label="Failed" value={s.failed.toLocaleString()} icon="alert" tone="c2" />
          <StatTile label="Tokens" value={(s.prompt_tokens + s.completion_tokens).toLocaleString()} icon="chart" tone="c3" />
        </div>
      ) : null}

      <section className="card stack" aria-label="Daily spend">
        <div className="row">
          <h2 style={{ marginRight: "auto" }}>Daily spend</h2>
          <label>
            By
            <select value={groupBy} onChange={(e) => setGroupBy(e.target.value as "service" | "model")}>
              <option value="service">service</option>
              <option value="model">model</option>
            </select>
          </label>
        </div>
        {daily.data ? <SpendChart rows={daily.data} /> : <p className="muted">Loading…</p>}
      </section>

      <section className="card stack" aria-label="Top users">
        <h2>Top users</h2>
        <table>
          <thead>
            <tr>
              <th>User</th>
              <th>Spend</th>
              <th>Requests</th>
              <th>Tokens</th>
            </tr>
          </thead>
          <tbody>
            {users.data?.length === 0 ? (
              <tr>
                <td colSpan={4} className="muted">
                  No usage.
                </td>
              </tr>
            ) : null}
            {users.data?.map((u) => (
              <tr key={u.user_id}>
                <td>{u.email ?? u.user_id}</td>
                <td>{money(u.spend)}</td>
                <td>{u.requests.toLocaleString()}</td>
                <td>{u.tokens.toLocaleString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="card stack" aria-label="Budgets">
        <h2>Budgets</h2>
        {budgets.data ? <BudgetBars budgets={budgets.data} /> : <p className="muted">Loading…</p>}
      </section>
    </div>
  );
}
