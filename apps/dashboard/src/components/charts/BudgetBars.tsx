import "../components.css";

export interface Budget {
  key_alias: string;
  spend: number;
  max_budget: number | null;
  budget_duration: string | null;
  budget_reset_at: string | null;
}

export function BudgetBars({ budgets }: { budgets: Budget[] }) {
  if (budgets.length === 0) return <p className="muted">No budgets configured.</p>;
  return (
    <table>
      <thead>
        <tr>
          <th>Key</th>
          <th>Spend</th>
          <th>Budget</th>
          <th>Resets</th>
        </tr>
      </thead>
      <tbody>
        {budgets.map((b) => {
          const pct = b.max_budget ? Math.min(100, (b.spend / b.max_budget) * 100) : 0;
          const level = pct >= 100 ? "danger" : pct >= 80 ? "warn" : "";
          return (
            <tr key={b.key_alias}>
              <td>{b.key_alias}</td>
              <td>${b.spend.toFixed(2)}</td>
              <td>
                {b.max_budget ? (
                  <div className="row">
                    <div
                      className="bar-track"
                      role="progressbar"
                      aria-label={`${b.key_alias} budget used`}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={Math.round(pct)}
                    >
                      <div className={`bar-fill ${level}`} style={{ width: `${pct}%` }} />
                    </div>
                    <span>
                      {Math.round(pct)}% of ${b.max_budget.toFixed(2)}
                    </span>
                  </div>
                ) : (
                  <span className="muted">no limit</span>
                )}
              </td>
              <td className="muted">
                {b.budget_reset_at ? new Date(b.budget_reset_at).toLocaleDateString() : "-"}
                {b.budget_duration ? ` (${b.budget_duration})` : ""}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
