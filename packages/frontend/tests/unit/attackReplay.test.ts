/**
 * Tests for lib/attackReplay.ts — §13.5 Attack Replay Theater.
 *
 * The theater's "adversary information" bar is the centrepiece of the
 * demo. The bar must:
 *
 *   1. Be deterministic — same flag → same step contribution every time.
 *      This is what lets us promise "no fake ML, no real user data".
 *   2. Be monotonically non-decreasing across the playback. The
 *      adversary doesn't *forget* knowledge between steps.
 *   3. Saturate at 1.0. Long sessions must not push the bar past
 *      100%, which would be visually nonsensical.
 *   4. Severity must dominate the score: a critical flag must always
 *      contribute strictly more than a warning, and a warning more
 *      than info, ceteris paribus.
 *   5. Empty audit history must produce exactly one EXAMPLE step so
 *      the demo isn't blank on a fresh environment.
 *
 * Pure module — no DOM, no clock dependency.
 */
import { describe, it, expect } from "vitest";
import type { AttackFlag, AuditEntry } from "../../../shared/types";
import {
  attackBonus,
  buildReplaySteps,
  clampStep,
  severityWeight,
  stepCaption,
  stepInformation,
} from "../../src/lib/attackReplay";

// ─── Fixtures ─────────────────────────────────────────────────────────────────

function flag(p: Partial<AttackFlag> = {}): AttackFlag {
  return {
    type: "differencing",
    severity: "warning",
    description: "test flag",
    related_query_ids: [],
    mitigation_applied: "noise_added",
    normalized_predicate: null,
    similarity_score: null,
    cluster_size: null,
    ...p,
  };
}

function entry(id: string, flags: AttackFlag[] = []): AuditEntry {
  return {
    event_id: `e-${id}`,
    timestamp: "2026-04-25T10:00:00Z",
    event_type: "query_completed",
    query_id: id,
    dataset_id: "ds1",
    epsilon_spent: 1,
    query_fingerprint: "fp",
    attack_flags: flags,
  };
}

// ─── Severity ordering ────────────────────────────────────────────────────────

describe("severityWeight", () => {
  it("orders critical > warning > info strictly", () => {
    expect(severityWeight("critical")).toBeGreaterThan(severityWeight("warning"));
    expect(severityWeight("warning")).toBeGreaterThan(severityWeight("info"));
    expect(severityWeight("info")).toBeGreaterThan(0);
  });
});

// ─── Bonus shape ──────────────────────────────────────────────────────────────

describe("attackBonus", () => {
  it("is zero when neither cluster nor similarity is reported", () => {
    expect(attackBonus(flag())).toBe(0);
  });

  it("similarity contributes linearly, capped at +0.10", () => {
    expect(attackBonus(flag({ similarity_score: 1 }))).toBeCloseTo(0.1, 6);
    expect(attackBonus(flag({ similarity_score: 0.5 }))).toBeCloseTo(0.05, 6);
    // Out-of-range similarity gets clamped (not unbounded).
    expect(attackBonus(flag({ similarity_score: 5 }))).toBeCloseTo(0.1, 6);
  });

  it("cluster bonus saturates as cluster size grows", () => {
    const small = attackBonus(flag({ cluster_size: 2 }));
    const huge = attackBonus(flag({ cluster_size: 1000 }));
    expect(huge).toBeGreaterThan(small);
    expect(huge).toBeLessThanOrEqual(0.1);
  });
});

// ─── stepInformation ──────────────────────────────────────────────────────────

describe("stepInformation", () => {
  it("is deterministic — same flag → same number", () => {
    const f = flag({
      severity: "critical",
      similarity_score: 0.7,
      cluster_size: 5,
    });
    expect(stepInformation(f)).toBe(stepInformation(f));
  });

  it("saturates at 0.45 — even max-everything can't take half the bar", () => {
    const f = flag({
      severity: "critical",
      similarity_score: 1,
      cluster_size: 1_000_000,
    });
    expect(stepInformation(f)).toBeLessThanOrEqual(0.45);
  });

  it("severity dominates the ordering with bonuses held constant", () => {
    const c = stepInformation(flag({ severity: "critical" }));
    const w = stepInformation(flag({ severity: "warning" }));
    const i = stepInformation(flag({ severity: "info" }));
    expect(c).toBeGreaterThan(w);
    expect(w).toBeGreaterThan(i);
  });
});

// ─── buildReplaySteps ─────────────────────────────────────────────────────────

describe("buildReplaySteps", () => {
  it("emits exactly one EXAMPLE step on empty input — never blank", () => {
    const steps = buildReplaySteps([]);
    expect(steps).toHaveLength(1);
    expect(steps[0].is_example).toBe(true);
    expect(steps[0].cumulative_information).toBeGreaterThan(0);
  });

  it("emits one step per attack flag, preserving audit order", () => {
    const steps = buildReplaySteps([
      entry("q1", [flag({ severity: "warning" })]),
      entry("q2", []),
      entry("q3", [flag({ severity: "critical" }), flag({ severity: "info" })]),
    ]);
    expect(steps.map((s) => s.query_id)).toEqual(["q1", "q3", "q3"]);
  });

  it("cumulative_information is monotonically non-decreasing", () => {
    const steps = buildReplaySteps([
      entry("q1", [flag({ severity: "warning" })]),
      entry("q2", [flag({ severity: "info" })]),
      entry("q3", [flag({ severity: "critical" })]),
    ]);
    for (let i = 1; i < steps.length; i++) {
      expect(steps[i].cumulative_information).toBeGreaterThanOrEqual(
        steps[i - 1].cumulative_information
      );
    }
  });

  it("clamps cumulative_information at 1.0 even on long chains", () => {
    // 30 critical flags with full bonuses — way more than 1.0 unsaturated.
    const longHistory: AuditEntry[] = Array.from({ length: 30 }, (_, i) =>
      entry(`q${i}`, [
        flag({ severity: "critical", similarity_score: 1, cluster_size: 100 }),
      ])
    );
    const steps = buildReplaySteps(longHistory);
    expect(steps[steps.length - 1].cumulative_information).toBe(1);
    // And the last several steps are pegged at 1.0, not oscillating.
    expect(steps[steps.length - 2].cumulative_information).toBe(1);
  });

  it("populates narrative + mitigation from the flag", () => {
    const f = flag({
      type: "averaging",
      mitigation_applied: "query_rewritten_with_extra_noise",
    });
    const steps = buildReplaySteps([entry("q1", [f])]);
    expect(steps[0].narrative).toMatch(/Averaging/);
    expect(steps[0].mitigation).toBe("query_rewritten_with_extra_noise");
  });
});

// ─── Caption + clamp helpers ──────────────────────────────────────────────────

describe("stepCaption", () => {
  it("includes the EXAMPLE marker for synthetic steps", () => {
    const [s] = buildReplaySteps([]);
    expect(stepCaption(s)).toMatch(/^\[EXAMPLE\]/);
  });

  it("includes the predicate when present", () => {
    const f = flag({ normalized_predicate: "age >= 30" });
    const [s] = buildReplaySteps([entry("q1", [f])]);
    expect(stepCaption(s)).toContain("predicate: age >= 30");
  });
});

describe("clampStep", () => {
  it("returns 0 for an empty step list", () => {
    expect(clampStep([], 99)).toBe(0);
  });

  it("clamps below zero to zero, above max to max", () => {
    const steps = buildReplaySteps([entry("q1", [flag()]), entry("q2", [flag()])]);
    expect(clampStep(steps, -5)).toBe(0);
    expect(clampStep(steps, 99)).toBe(steps.length - 1);
    expect(clampStep(steps, 1)).toBe(1);
  });
});
