/** Stacked daily spend bars, one series per group (service or model). */
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import "../components.css";

export interface DailyRow {
  day: string;
  group: string;
  spend: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  requests?: number;
  failed?: number;
}

export const PALETTE = ["#5a8c99", "#f6c90e", "#e07a3f", "#8fa3b0", "#2e4750", "#c9a227", "#7fae8e", "#6b7785"];

export function pivot(rows: DailyRow[]): { data: Record<string, string | number>[]; groups: string[] } {
  const groups = [...new Set(rows.map((r) => r.group))].sort();
  const byDay = new Map<string, Record<string, string | number>>();
  for (const r of rows) {
    const entry = byDay.get(r.day) ?? { day: r.day };
    entry[r.group] = Number(entry[r.group] ?? 0) + r.spend;
    byDay.set(r.day, entry);
  }
  const data = [...byDay.values()].sort((a, b) => String(a.day).localeCompare(String(b.day)));
  return { data, groups };
}

export function SpendChart({ rows }: { rows: DailyRow[] }) {
  const { data, groups } = pivot(rows);
  if (data.length === 0) return <p className="muted">No spend in this period.</p>;
  return (
    <div className="chart-box" role="img" aria-label="Daily spend chart">
      <ResponsiveContainer width="100%" height="100%" initialDimension={{ width: 640, height: 280 }}>
        <BarChart data={data}>
          <CartesianGrid strokeDasharray="3 3" />
          <XAxis dataKey="day" />
          <YAxis tickFormatter={(v: number) => `$${v}`} />
          <Tooltip formatter={(v) => `$${Number(v).toFixed(4)}`} />
          <Legend />
          {groups.map((g, i) => (
            <Bar key={g} dataKey={g} stackId="spend" fill={PALETTE[i % PALETTE.length]} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
