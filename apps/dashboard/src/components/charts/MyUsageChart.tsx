/** A user's own daily usage: stacked bars for messages, LLM calls and tool calls, with cost as a
 * line on a second axis. */
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import type { MyDailyUsage } from "../../api/types";
import "../components.css";

export const SERIES = [
  { key: "messages", label: "Messages", color: "#5a8c99" },
  { key: "llm_calls", label: "LLM calls", color: "#f6c90e" },
  { key: "tool_calls", label: "Tool calls", color: "#8fa3b0" },
] as const;
export const COST_COLOR = "#e07a3f";

const shortDay = (iso: string) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });

export function MyUsageChart({ rows }: { rows: MyDailyUsage[] }) {
  return (
    <div className="stack tight">
      <div className="legend" aria-hidden="true">
        {SERIES.map((s) => (
          <span key={s.key}>
            <i style={{ background: s.color }} />
            {s.label}
          </span>
        ))}
        <span>
          <i style={{ background: COST_COLOR, height: 3, borderRadius: 2 }} />
          Cost
        </span>
      </div>
      <div className="chart-box" role="img" aria-label="Daily usage chart">
        <ResponsiveContainer width="100%" height="100%" initialDimension={{ width: 720, height: 300 }}>
          <ComposedChart data={rows} margin={{ top: 8, right: 4, left: -12, bottom: 0 }}>
            <CartesianGrid vertical={false} strokeDasharray="3 4" />
            <XAxis dataKey="day" tickFormatter={shortDay} tickLine={false} axisLine={false} minTickGap={24} />
            <YAxis yAxisId="count" allowDecimals={false} tickLine={false} axisLine={false} width={44} />
            <YAxis
              yAxisId="cost"
              orientation="right"
              tickLine={false}
              axisLine={false}
              width={56}
              tickFormatter={(v: number) => `$${v < 1 ? v.toFixed(2) : v.toFixed(0)}`}
            />
            <Tooltip
              cursor={{ fill: "var(--accent-soft)" }}
              labelFormatter={(label) => shortDay(String(label))}
              formatter={(value, name) =>
                name === "Cost" ? [`$${Number(value).toFixed(4)}`, name] : [Number(value).toLocaleString(), name]
              }
            />
            {SERIES.map((s, i) => (
              <Bar
                key={s.key}
                yAxisId="count"
                dataKey={s.key}
                name={s.label}
                stackId="usage"
                fill={s.color}
                radius={i === SERIES.length - 1 ? [4, 4, 0, 0] : [0, 0, 0, 0]}
                maxBarSize={22}
              />
            ))}
            <Line
              yAxisId="cost"
              type="monotone"
              dataKey="cost"
              name="Cost"
              stroke={COST_COLOR}
              strokeWidth={2.2}
              dot={false}
              activeDot={{ r: 4 }}
            />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
