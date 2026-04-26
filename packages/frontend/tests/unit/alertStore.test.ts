import { describe, it, expect, beforeEach, vi } from "vitest";
import { useAlertStore } from "../../src/stores/alertStore";
import type { BudgetWarningEvent, AttackFlag } from "../../../shared/types";

function makeWarning(threshold: number = 80): BudgetWarningEvent {
  return {
    type: "budget_warning",
    timestamp: new Date().toISOString(),
    threshold_pct: threshold,
    remaining_epsilon: 2.0,
    scope: "global",
    dataset_id: null,
  };
}

function makeFlag(type: AttackFlag["type"] = "differencing"): AttackFlag {
  return {
    type,
    severity: "warning",
    description: "test flag",
    related_query_ids: ["q1"],
    mitigation_applied: "noise_injection",
  };
}

beforeEach(() => {
  useAlertStore.setState({ budgetWarnings: [], attackAlerts: [] });
});

// ─── addBudgetWarning ─────────────────────────────────────────────────────────

describe("addBudgetWarning", () => {
  it("appends to budgetWarnings", () => {
    useAlertStore.getState().addBudgetWarning(makeWarning(80));
    expect(useAlertStore.getState().budgetWarnings).toHaveLength(1);
  });

  it("preserves existing warnings", () => {
    useAlertStore.getState().addBudgetWarning(makeWarning(80));
    useAlertStore.getState().addBudgetWarning(makeWarning(90));
    expect(useAlertStore.getState().budgetWarnings).toHaveLength(2);
  });

  it("stores the event object", () => {
    const w = makeWarning(75);
    useAlertStore.getState().addBudgetWarning(w);
    expect(useAlertStore.getState().budgetWarnings[0].threshold_pct).toBe(75);
  });
});

// ─── clearBudgetWarnings ──────────────────────────────────────────────────────

describe("clearBudgetWarnings", () => {
  it("empties the budgetWarnings array", () => {
    useAlertStore.getState().addBudgetWarning(makeWarning());
    useAlertStore.getState().addBudgetWarning(makeWarning());
    useAlertStore.getState().clearBudgetWarnings();
    expect(useAlertStore.getState().budgetWarnings).toHaveLength(0);
  });

  it("is a no-op when already empty", () => {
    useAlertStore.getState().clearBudgetWarnings();
    expect(useAlertStore.getState().budgetWarnings).toHaveLength(0);
  });
});

// ─── addAttackFlag ────────────────────────────────────────────────────────────

describe("addAttackFlag", () => {
  it("appends an alert with seenAt timestamp", () => {
    const before = Date.now();
    useAlertStore.getState().addAttackFlag(makeFlag(), "q1");
    const after = Date.now();
    const alert = useAlertStore.getState().attackAlerts[0];
    expect(alert).toBeDefined();
    expect(alert.seenAt).toBeGreaterThanOrEqual(before);
    expect(alert.seenAt).toBeLessThanOrEqual(after);
  });

  it("stores queryId and flag", () => {
    useAlertStore.getState().addAttackFlag(makeFlag("averaging"), "q-abc");
    const alert = useAlertStore.getState().attackAlerts[0];
    expect(alert.queryId).toBe("q-abc");
    expect(alert.flag.type).toBe("averaging");
  });

  it("accumulates multiple alerts", () => {
    useAlertStore.getState().addAttackFlag(makeFlag("differencing"), "q1");
    useAlertStore.getState().addAttackFlag(makeFlag("averaging"), "q2");
    expect(useAlertStore.getState().attackAlerts).toHaveLength(2);
  });

  it("does not affect budgetWarnings", () => {
    useAlertStore.getState().addBudgetWarning(makeWarning());
    useAlertStore.getState().addAttackFlag(makeFlag(), "q1");
    expect(useAlertStore.getState().budgetWarnings).toHaveLength(1);
  });
});
