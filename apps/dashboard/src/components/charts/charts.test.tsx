import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it } from "vitest";

import { BudgetBars } from "./BudgetBars";
import { SpendChart, pivot } from "./SpendChart";

afterEach(cleanup);

beforeAll(() => {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

describe("charts", () => {
  it("pivots rows by day and group", () => {
    const { data, groups } = pivot([
      { day: "2026-10-02", group: "b", spend: 1 },
      { day: "2026-10-01", group: "a", spend: 2 },
      { day: "2026-10-01", group: "a", spend: 1 },
    ]);
    expect(groups).toEqual(["a", "b"]);
    expect(data).toEqual([
      { day: "2026-10-01", a: 3 },
      { day: "2026-10-02", b: 1 },
    ]);
  });

  it("smoke-renders the chart and empty state", () => {
    const { unmount } = render(<SpendChart rows={[{ day: "2026-10-01", group: "agent", spend: 1.5 }]} />);
    expect(screen.getByRole("img", { name: "Daily spend chart" })).toBeInTheDocument();
    unmount();
    render(<SpendChart rows={[]} />);
    expect(screen.getByText("No spend in this period.")).toBeInTheDocument();
  });

  it("renders budget bars", () => {
    render(
      <BudgetBars
        budgets={[
          { key_alias: "agent", spend: 9, max_budget: 10, budget_duration: "30d", budget_reset_at: null },
          { key_alias: "brain", spend: 1, max_budget: null, budget_duration: null, budget_reset_at: null },
        ]}
      />,
    );
    expect(screen.getByRole("progressbar", { name: "agent budget used" })).toHaveAttribute("aria-valuenow", "90");
    expect(screen.getByText("no limit")).toBeInTheDocument();
  });
});
