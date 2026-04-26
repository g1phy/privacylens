import { describe, it, expect, beforeEach } from "vitest";
import { useBudgetStore } from "../../src/stores/budgetStore";
import type { BudgetSnapshot } from "../../../shared/types";

// ─── Test helpers ─────────────────────────────────────────────────────────────

function makeSnapshot(remaining: number, total = 10.0): BudgetSnapshot {
  return {
    global: { total, consumed: total - remaining, remaining, reserved: 0 },
    datasets: [],
    budget_exhausted: remaining <= 0,
  };
}

// Reset store between tests
beforeEach(() => {
  useBudgetStore.setState({
    snapshot: null,
    reservations: new Map(),
    isExhausted: false,
  });
});

// ─── applyServerSnapshot ──────────────────────────────────────────────────────

describe("applyServerSnapshot", () => {
  it("stores the snapshot", () => {
    const snap = makeSnapshot(7.5);
    useBudgetStore.getState().applyServerSnapshot(snap);
    expect(useBudgetStore.getState().snapshot).toBe(snap);
  });

  it("sets isExhausted when budget_exhausted is true", () => {
    useBudgetStore.getState().applyServerSnapshot(makeSnapshot(0));
    expect(useBudgetStore.getState().isExhausted).toBe(true);
  });

  it("clears isExhausted when budget_exhausted is false", () => {
    useBudgetStore.setState({ isExhausted: true });
    useBudgetStore.getState().applyServerSnapshot(makeSnapshot(5.0));
    expect(useBudgetStore.getState().isExhausted).toBe(false);
  });

  it("replaces previous snapshot entirely", () => {
    useBudgetStore.getState().applyServerSnapshot(makeSnapshot(9.0));
    useBudgetStore.getState().applyServerSnapshot(makeSnapshot(7.5));
    expect(useBudgetStore.getState().snapshot!.global.remaining).toBe(7.5);
  });
});

// ─── addReservation / removeReservation ───────────────────────────────────────

describe("addReservation", () => {
  it("adds a reservation keyed by queryIdTemp", () => {
    useBudgetStore.getState().addReservation("draft-1", 1.0);
    const r = useBudgetStore.getState().reservations;
    expect(r.has("draft-1")).toBe(true);
    expect(r.get("draft-1")!.epsilon).toBe(1.0);
  });

  it("supports multiple concurrent reservations", () => {
    useBudgetStore.getState().addReservation("draft-1", 0.5);
    useBudgetStore.getState().addReservation("draft-2", 2.0);
    const r = useBudgetStore.getState().reservations;
    expect(r.size).toBe(2);
  });

  it("overwrites existing reservation with same id", () => {
    useBudgetStore.getState().addReservation("draft-1", 0.5);
    useBudgetStore.getState().addReservation("draft-1", 1.0);
    expect(useBudgetStore.getState().reservations.get("draft-1")!.epsilon).toBe(1.0);
    expect(useBudgetStore.getState().reservations.size).toBe(1);
  });
});

describe("removeReservation", () => {
  it("removes the reservation by id", () => {
    useBudgetStore.getState().addReservation("draft-1", 1.0);
    useBudgetStore.getState().removeReservation("draft-1");
    expect(useBudgetStore.getState().reservations.has("draft-1")).toBe(false);
  });

  it("is a no-op for unknown id", () => {
    useBudgetStore.getState().addReservation("draft-1", 1.0);
    useBudgetStore.getState().removeReservation("draft-99");
    expect(useBudgetStore.getState().reservations.size).toBe(1);
  });

  it("does not mutate snapshot when removing", () => {
    const snap = makeSnapshot(7.5);
    useBudgetStore.getState().applyServerSnapshot(snap);
    useBudgetStore.getState().addReservation("draft-1", 1.0);
    useBudgetStore.getState().removeReservation("draft-1");
    expect(useBudgetStore.getState().snapshot!.global.remaining).toBe(7.5);
  });
});

// ─── getEffectiveRemaining ────────────────────────────────────────────────────

describe("getEffectiveRemaining", () => {
  it("returns 0 when no snapshot", () => {
    expect(useBudgetStore.getState().getEffectiveRemaining()).toBe(0);
  });

  it("returns snapshot.global.remaining (server is authoritative)", () => {
    useBudgetStore.getState().applyServerSnapshot(makeSnapshot(4.847));
    expect(useBudgetStore.getState().getEffectiveRemaining()).toBeCloseTo(4.847);
  });

  it("does NOT subtract in-flight reservations (server handles that)", () => {
    useBudgetStore.getState().applyServerSnapshot(makeSnapshot(5.0));
    useBudgetStore.getState().addReservation("draft-1", 1.0);
    useBudgetStore.getState().addReservation("draft-2", 2.0);
    // Rule: never compute remaining - epsilon on the client
    expect(useBudgetStore.getState().getEffectiveRemaining()).toBe(5.0);
  });
});

// ─── setExhausted ─────────────────────────────────────────────────────────────

describe("setExhausted", () => {
  it("marks budget as exhausted", () => {
    useBudgetStore.getState().setExhausted(true);
    expect(useBudgetStore.getState().isExhausted).toBe(true);
  });

  it("is idempotent — calling twice stays true", () => {
    useBudgetStore.getState().setExhausted(true);
    useBudgetStore.getState().setExhausted(true);
    expect(useBudgetStore.getState().isExhausted).toBe(true);
  });

  it("can be reset to false", () => {
    useBudgetStore.getState().setExhausted(true);
    useBudgetStore.getState().setExhausted(false);
    expect(useBudgetStore.getState().isExhausted).toBe(false);
  });
});
