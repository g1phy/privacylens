/**
 * Tests for lib/timeMachine.ts — §13.6 Privacy Time Machine.
 *
 * The Time Machine is read-only: it never spends ε, never
 * resamples, never mutates state. These tests pin the four contracts
 * that make the scrubber correct:
 *
 *   1. `timelineFromHistory` is order-preserving and additive — the
 *      cumulative ε at step k equals the sum of `epsilon_spent` from
 *      step 0 through k.
 *   2. `snapshotAt` clamps out-of-range indices and returns a sane
 *      "before any query" snapshot at -1.
 *   3. Flag accumulation is deduped by (type, query_id, predicate)
 *      so the same `differencing` flag fires once even when it
 *      appears on both the source and target query envelopes.
 *   4. `buildReplayJson` emits the documented schema tag and
 *      redacted per-step shape (no result rows leak through).
 *   5. `canBranchAt` mirrors `canReopen` semantics — true iff the
 *      originating draft is still in the session draft cache.
 *
 * All pure — no DOM, no clock dependency beyond the optional `now`.
 */
import { describe, it, expect } from "vitest";
import type {
  AttackFlag,
  QueryResultEnvelope,
} from "../../../shared/types";
import {
  REPLAY_SCHEMA,
  buildReplayJson,
  canBranchAt,
  snapshotAt,
  timelineFromHistory,
} from "../../src/lib/timeMachine";

// ─── Fixtures ─────────────────────────────────────────────────────────────────

function envelope(
  partial: {
    id: string;
    eps?: number;
    flags?: AttackFlag[];
    cached?: boolean;
    simulated?: boolean;
    total?: number;
  }
): QueryResultEnvelope {
  const total = partial.total ?? 10;
  const scope = { total, consumed: 0, remaining: total, reserved: 0 };
  return {
    query_id: partial.id,
    status: "completed",
    simulated: partial.simulated ?? false,
    cached: partial.cached ?? false,
    cache_expires_at: partial.cached ? "2026-04-25T13:00:00.000Z" : null,
    result: {
      rows: [],
      total_rows: 0,
      suppressed_row_count: 0,
      noise_metadata: {
        mechanism: "laplace",
        composition_method: "sequential",
        columns: {},
      },
    },
    privacy_accounting: {
      requested_epsilon: partial.eps ?? 0,
      effective_epsilon: partial.eps ?? 0,
      epsilon_spent: partial.eps ?? 0,
      delta_spent: 0,
      mechanism_used: "laplace",
      composition_method: "sequential",
      from_cache: partial.cached ?? false,
    },
    budget: { global: scope, datasets: [], budget_exhausted: false },
    attack_flags: partial.flags ?? [],
    query_metadata: {
      execution_time_ms: 1,
      rows_scanned: 0,
      sensitivity_computed: {},
      query_rewritten: false,
      outlier_records_excluded: 0,
    },
    simulation: null,
  };
}

function flag(
  type: AttackFlag["type"],
  severity: AttackFlag["severity"] = "warning",
  predicate: string | null = null
): AttackFlag {
  return {
    type,
    severity,
    description: `${type} flag`,
    related_query_ids: [],
    mitigation_applied: "noise_added",
    normalized_predicate: predicate,
  };
}

// ─── timelineFromHistory ──────────────────────────────────────────────────────

describe("timelineFromHistory", () => {
  it("preserves chronological order", () => {
    const tl = timelineFromHistory([
      envelope({ id: "a", eps: 1 }),
      envelope({ id: "b", eps: 0.5 }),
      envelope({ id: "c", eps: 0.25 }),
    ]);
    expect(tl.ticks.map((t) => t.query_id)).toEqual(["a", "b", "c"]);
    expect(tl.ticks.map((t) => t.index)).toEqual([0, 1, 2]);
  });

  it("cumulative_epsilon is the prefix sum of epsilon_spent", () => {
    const tl = timelineFromHistory([
      envelope({ id: "a", eps: 1 }),
      envelope({ id: "b", eps: 0.5 }),
      envelope({ id: "c", eps: 0.25 }),
    ]);
    expect(tl.ticks.map((t) => t.cumulative_epsilon)).toEqual([1, 1.5, 1.75]);
  });

  it("budget_total is taken from the first envelope's global.total", () => {
    const tl = timelineFromHistory([
      envelope({ id: "a", eps: 1, total: 25 }),
      envelope({ id: "b", eps: 1, total: 99 }),
    ]);
    expect(tl.budget_total).toBe(25);
  });

  it("worst_severity is critical > warning > info > null", () => {
    const tl = timelineFromHistory([
      envelope({ id: "a", flags: [flag("differencing", "info")] }),
      envelope({ id: "b", flags: [flag("differencing", "warning"), flag("averaging", "critical")] }),
      envelope({ id: "c", flags: [] }),
    ]);
    expect(tl.ticks[0].worst_severity).toBe("info");
    expect(tl.ticks[1].worst_severity).toBe("critical");
    expect(tl.ticks[2].worst_severity).toBe(null);
  });

  it("flags cache_hit when envelope.cached or from_cache", () => {
    const tl = timelineFromHistory([
      envelope({ id: "a", cached: true, eps: 0 }),
      envelope({ id: "b" }),
    ]);
    expect(tl.ticks[0].cache_hit).toBe(true);
    expect(tl.ticks[1].cache_hit).toBe(false);
  });

  it("returns an empty timeline for empty history", () => {
    const tl = timelineFromHistory([]);
    expect(tl.ticks).toEqual([]);
    expect(tl.budget_total).toBe(0);
  });
});

// ─── snapshotAt ───────────────────────────────────────────────────────────────

describe("snapshotAt", () => {
  const tl = timelineFromHistory([
    envelope({ id: "a", eps: 1, flags: [flag("differencing", "warning", "x>5")] }),
    envelope({ id: "b", eps: 0.5, flags: [flag("averaging", "critical", "y=2")] }),
    envelope({ id: "c", eps: 0.25 }),
  ]);

  it("returns the 'before-any-query' snapshot at index -1", () => {
    const s = snapshotAt(tl, -1);
    expect(s.index).toBe(-1);
    expect(s.tick).toBeNull();
    expect(s.cumulative_epsilon).toBe(0);
    expect(s.budget_remaining).toBe(tl.budget_total);
    expect(s.flags).toEqual([]);
  });

  it("clamps oversized indices to the last tick", () => {
    const s = snapshotAt(tl, 999);
    expect(s.index).toBe(2);
    expect(s.tick?.query_id).toBe("c");
    expect(s.cumulative_epsilon).toBe(1.75);
  });

  it("budget_remaining is total − cumulative, clamped at 0", () => {
    // All 3 queries: cumulative = 1.75, total = 10, remaining = 8.25
    const s = snapshotAt(tl, 2);
    expect(s.budget_remaining).toBeCloseTo(10 - 1.75, 6);
  });

  it("flag accumulation is deduped on (type, query_id, predicate)", () => {
    // Same query reports the same flag twice — should appear once.
    const dupTl = timelineFromHistory([
      envelope({
        id: "a",
        flags: [
          flag("differencing", "warning", "x>5"),
          flag("differencing", "warning", "x>5"),
        ],
      }),
    ]);
    const s = snapshotAt(dupTl, 0);
    expect(s.flags).toHaveLength(1);
  });

  it("returns the degenerate snapshot for an empty timeline", () => {
    const s = snapshotAt({ ticks: [], budget_total: 0 }, 5);
    expect(s.tick).toBeNull();
    expect(s.flags).toEqual([]);
  });
});

// ─── buildReplayJson ──────────────────────────────────────────────────────────

describe("buildReplayJson", () => {
  it("stamps the schema tag and ISO timestamp", () => {
    const tl = timelineFromHistory([envelope({ id: "a", eps: 1 })]);
    const out = buildReplayJson(tl, new Date("2026-04-25T12:00:00Z"));
    expect(out.schema).toBe(REPLAY_SCHEMA);
    expect(out.exported_at).toBe("2026-04-25T12:00:00.000Z");
  });

  it("emits one redacted step per tick — no result rows leak through", () => {
    const tl = timelineFromHistory([
      envelope({ id: "a", eps: 1, flags: [flag("differencing", "warning", "x>5")] }),
    ]);
    const out = buildReplayJson(tl);
    expect(out.step_count).toBe(1);
    expect(out.steps).toHaveLength(1);
    expect(out.steps[0].query_id).toBe("a");
    expect(out.steps[0].attack_flags).toEqual([
      {
        type: "differencing",
        severity: "warning",
        description: "differencing flag",
        mitigation_applied: "noise_added",
        normalized_predicate: "x>5",
      },
    ]);
    // Make sure the step doesn't accidentally drag the full envelope along.
    expect(out.steps[0]).not.toHaveProperty("envelope");
    expect(out.steps[0]).not.toHaveProperty("result");
  });

  it("preserves cumulative_epsilon prefix sums in the export", () => {
    const tl = timelineFromHistory([
      envelope({ id: "a", eps: 1 }),
      envelope({ id: "b", eps: 0.5 }),
    ]);
    const out = buildReplayJson(tl);
    expect(out.steps.map((s) => s.cumulative_epsilon)).toEqual([1, 1.5]);
  });
});

// ─── canBranchAt ──────────────────────────────────────────────────────────────

describe("canBranchAt", () => {
  const tl = timelineFromHistory([envelope({ id: "a", eps: 1 })]);

  it("false when there's no tick (snapshot at -1)", () => {
    const s = snapshotAt(tl, -1);
    expect(canBranchAt(s, new Map([["a", { fake: 1 }]]))).toBe(false);
  });

  it("true iff the tick's query_id is in the draft cache", () => {
    const s = snapshotAt(tl, 0);
    expect(canBranchAt(s, new Map([["a", { fake: 1 }]]))).toBe(true);
    expect(canBranchAt(s, new Map())).toBe(false);
  });
});
