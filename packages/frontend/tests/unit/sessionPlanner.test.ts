/**
 * Tests for lib/sessionPlanner.ts — pure budget arithmetic behind the
 * Session Budget Planner. No React here; commit ordering (which needs a
 * mocked useSubmitQuery) is tested at the component layer.
 */
import { describe, it, expect } from "vitest";
import {
  cumulativeEpsilons,
  makeEmptyCard,
  planTotals,
  rebalancePlan,
  type PlanCard,
} from "../../src/lib/sessionPlanner";

function card(partial: Partial<PlanCard> = {}): PlanCard {
  return {
    id: partial.id ?? "c1",
    label: partial.label ?? "step",
    datasetId: partial.datasetId ?? "employees_demo",
    sql: partial.sql ?? "SELECT COUNT(*) FROM employees_demo",
    epsilon: partial.epsilon ?? 1.0,
    mechanism: partial.mechanism ?? "auto",
    minGroupSize: partial.minGroupSize ?? 5,
    commitStatus: partial.commitStatus ?? "idle",
  };
}

// ── cumulativeEpsilons ───────────────────────────────────────────────────────

describe("cumulativeEpsilons", () => {
  it("empty plan → empty cumulative", () => {
    expect(cumulativeEpsilons([])).toEqual([]);
  });

  it("single card → cumulative = epsilon", () => {
    expect(cumulativeEpsilons([card({ epsilon: 0.5 })])).toEqual([0.5]);
  });

  it("sum runs monotonically non-decreasing", () => {
    const cards = [
      card({ id: "a", epsilon: 0.2 }),
      card({ id: "b", epsilon: 0.3 }),
      card({ id: "c", epsilon: 1.0 }),
    ];
    expect(cumulativeEpsilons(cards)).toEqual([0.2, 0.5, 1.5]);
  });
});

// ── planTotals ───────────────────────────────────────────────────────────────

describe("planTotals", () => {
  it("reports zero total for empty plan (never exhausted)", () => {
    const t = planTotals([], 1.0);
    expect(t.total).toBe(0);
    expect(t.firstOverIndex).toBeNull();
    expect(t.budgetExhausted).toBe(false);
  });

  it("identifies the first card that breaks the cap", () => {
    const cards = [
      card({ id: "a", epsilon: 0.4 }),
      card({ id: "b", epsilon: 0.4 }),
      card({ id: "c", epsilon: 0.5 }),
    ];
    const t = planTotals(cards, 1.0);
    expect(t.firstOverIndex).toBe(2); // 0.4 + 0.4 + 0.5 = 1.3 > 1.0
    expect(t.deficit).toBeCloseTo(0.3, 6);
  });

  it("no firstOverIndex when every card fits", () => {
    const cards = [card({ epsilon: 0.3 }), card({ epsilon: 0.4 })];
    const t = planTotals(cards, 1.0);
    expect(t.firstOverIndex).toBeNull();
    expect(t.deficit).toBe(0);
  });

  it("single huge card → budget exhausted at index 0", () => {
    const cards = [card({ epsilon: 5.0 })];
    const t = planTotals(cards, 1.0);
    expect(t.firstOverIndex).toBe(0);
    expect(t.budgetExhausted).toBe(true);
  });

  it("treats cards that sum to exactly the cap as fitting", () => {
    const cards = [card({ epsilon: 0.5 }), card({ epsilon: 0.5 })];
    const t = planTotals(cards, 1.0);
    expect(t.firstOverIndex).toBeNull();
  });
});

// ── rebalancePlan ────────────────────────────────────────────────────────────

describe("rebalancePlan", () => {
  it("empty plan → empty plan", () => {
    expect(rebalancePlan([], 1.0)).toEqual([]);
  });

  it("is a no-op when the plan already fits", () => {
    const cards = [
      card({ id: "a", epsilon: 0.3 }),
      card({ id: "b", epsilon: 0.4 }),
    ];
    const out = rebalancePlan(cards, 1.0);
    expect(out.map((c) => c.epsilon)).toEqual([0.3, 0.4]);
  });

  it("proportionally scales cards when total exceeds cap", () => {
    const cards = [
      card({ id: "a", epsilon: 2.0 }),
      card({ id: "b", epsilon: 2.0 }),
    ];
    const out = rebalancePlan(cards, 1.0);
    const total = out.reduce((s, c) => s + c.epsilon, 0);
    // After rounding to 2 dp, total is close to cap
    expect(total).toBeGreaterThanOrEqual(0.9);
    expect(total).toBeLessThanOrEqual(1.1);
    // Ratio preserved (both halved equally) — small rounding tolerance
    expect(out[0].epsilon).toBeCloseTo(out[1].epsilon, 2);
  });

  it("respects the floor: no card ends up below the min", () => {
    const cards = [
      card({ id: "a", epsilon: 100 }),
      card({ id: "b", epsilon: 100 }),
    ];
    const out = rebalancePlan(cards, 0.01, 0.05);
    for (const c of out) {
      expect(c.epsilon).toBeGreaterThanOrEqual(0.05);
    }
  });

  it("clears stale commit state on each rebalanced card", () => {
    const cards = [
      card({
        id: "a",
        epsilon: 2.0,
        commitStatus: "succeeded",
        committedQueryId: "qid",
      }),
      card({ id: "b", epsilon: 2.0, commitStatus: "failed", commitError: "x" }),
    ];
    const out = rebalancePlan(cards, 1.0);
    for (const c of out) {
      expect(c.commitStatus).toBe("idle");
      expect(c.commitError).toBeUndefined();
      expect(c.committedQueryId).toBeUndefined();
    }
  });

  it("does not mutate the input array", () => {
    const cards = [card({ id: "a", epsilon: 2.0 }), card({ id: "b", epsilon: 2.0 })];
    const original = cards.map((c) => c.epsilon);
    rebalancePlan(cards, 1.0);
    expect(cards.map((c) => c.epsilon)).toEqual(original);
  });
});

// ── makeEmptyCard ────────────────────────────────────────────────────────────

describe("makeEmptyCard", () => {
  it("labels by 1-based index", () => {
    expect(makeEmptyCard({ datasetId: "d", index: 0 }).label).toBe("Step 1");
    expect(makeEmptyCard({ datasetId: "d", index: 2 }).label).toBe("Step 3");
  });

  it("defaults to auto mechanism with no delta", () => {
    const c = makeEmptyCard({ datasetId: "d", index: 0 });
    expect(c.mechanism).toBe("auto");
    expect(c.delta).toBeUndefined();
  });

  it("generates unique ids on repeated calls", () => {
    const a = makeEmptyCard({ datasetId: "d", index: 0 }).id;
    const b = makeEmptyCard({ datasetId: "d", index: 0 }).id;
    expect(a).not.toBe(b);
  });
});
