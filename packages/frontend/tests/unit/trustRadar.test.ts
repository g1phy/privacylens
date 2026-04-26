/**
 * Tests for lib/trustRadar.ts — §13.3 Trust Radar.
 *
 * The radar's value hinges on three properties:
 *   1. The axes match a reviewer's intuition: high-SNR + no-attack
 *      envelopes score > 0.7 on every axis.
 *   2. A single critical attack drags attackCalm to 0 — no amount
 *      of pristine SNR should rescue a result with a known leak.
 *   3. `radarSeverity` / `weakestAxis` are stable and tell the same
 *      story as the numeric values.
 *
 * These are pure functions, so no DOM / timers involved.
 */
import { describe, it, expect } from "vitest";
import type {
  QueryResultEnvelope,
  ColumnNoiseMetadata,
  AttackFlag,
} from "../../../shared/types";
import {
  computeTrustAxes,
  radarSeverity,
  scoreAttackCalm,
  scoreCiTightness,
  scoreFreshness,
  scoreSignalStrength,
  weakestAxis,
} from "../../src/lib/trustRadar";

// ─── Fixtures ─────────────────────────────────────────────────────────────────

function col(overrides: Partial<ColumnNoiseMetadata> = {}): ColumnNoiseMetadata {
  return {
    noise_scale: 1,
    sensitivity: 1,
    mechanism: "laplace",
    ci_half_width_68: 1.1,
    ci_half_width_95: 3.0,
    ci_half_width_99: 4.6,
    signal_to_noise_ratio: 10,
    noise_dominates: false,
    noise_level: "low",
    uncertainty_type: "additive",
    ...overrides,
  } as ColumnNoiseMetadata;
}

function envelope(overrides: Partial<QueryResultEnvelope> = {}): QueryResultEnvelope {
  const scope = { total: 10, consumed: 0.5, remaining: 9.5, reserved: 0 };
  return {
    query_id: "q-test",
    status: "completed",
    simulated: false,
    cached: false,
    cache_expires_at: null,
    result: {
      rows: [],
      total_rows: 0,
      suppressed_row_count: 0,
      noise_metadata: {
        mechanism: "laplace",
        composition_method: "sequential",
        columns: { "value": col() },
      },
    },
    privacy_accounting: {
      requested_epsilon: 1,
      effective_epsilon: 1,
      epsilon_spent: 1,
      delta_spent: 0,
      mechanism_used: "laplace",
      composition_method: "sequential",
      from_cache: false,
    },
    budget: {
      global: scope,
      datasets: [],
      budget_exhausted: false,
    },
    attack_flags: [],
    query_metadata: {
      execution_time_ms: 1,
      rows_scanned: 0,
      sensitivity_computed: {},
      query_rewritten: false,
      outlier_records_excluded: 0,
    },
    simulation: null,
    ...overrides,
  } as QueryResultEnvelope;
}

function flag(severity: AttackFlag["severity"]): AttackFlag {
  return {
    type: "differencing",
    severity,
    description: "",
    cross_user: false,
    reason_code: null,
    similarity_score: null,
    cluster_size: null,
    related_query_ids: [],
    related_user_ids: null,
    normalized_predicate: null,
    mitigation_applied: "noise",
  } as unknown as AttackFlag;
}

// ─── scoreSignalStrength ──────────────────────────────────────────────────────

describe("scoreSignalStrength", () => {
  it("high SNR approaches 1", () => {
    expect(scoreSignalStrength([col({ signal_to_noise_ratio: 1000 })])).toBeGreaterThan(0.99);
  });

  it("SNR of 1 ⇒ 0.5", () => {
    expect(scoreSignalStrength([col({ signal_to_noise_ratio: 1 })])).toBeCloseTo(0.5, 2);
  });

  it("SNR 0 ⇒ 0", () => {
    expect(scoreSignalStrength([col({ signal_to_noise_ratio: 0 })])).toBe(0);
  });

  it("uses the *worst* column (min SNR, not mean)", () => {
    const good = col({ signal_to_noise_ratio: 1000 });
    const bad = col({ signal_to_noise_ratio: 0.2 });
    // If we averaged, score would be ~0.75. Min says "trust = lowest axis".
    expect(scoreSignalStrength([good, bad])).toBeLessThan(0.3);
  });

  it("empty column list ⇒ 0", () => {
    expect(scoreSignalStrength([])).toBe(0);
  });
});

// ─── scoreCiTightness ─────────────────────────────────────────────────────────

describe("scoreCiTightness", () => {
  it("tight CI relative to noise scale ⇒ high score", () => {
    // ci_half_width_95 = 0.1·noise_scale → very tight → score close to 1
    expect(
      scoreCiTightness([col({ noise_scale: 10, ci_half_width_95: 1 })])
    ).toBeGreaterThan(0.9);
  });

  it("wide CI relative to noise scale ⇒ low score", () => {
    // ci_half_width_95 = 4·σ → ratio = 1.0 → score = 0
    expect(
      scoreCiTightness([col({ noise_scale: 1, ci_half_width_95: 4 })])
    ).toBeCloseTo(0, 2);
  });
});

// ─── scoreAttackCalm ──────────────────────────────────────────────────────────

describe("scoreAttackCalm", () => {
  it("no flags ⇒ 1", () => {
    expect(scoreAttackCalm([])).toBe(1);
  });

  it("info-severity reduces score moderately", () => {
    const s = scoreAttackCalm([flag("info")]);
    expect(s).toBeGreaterThan(0.7);
    expect(s).toBeLessThan(1);
  });

  it("one critical flag drops score to 0", () => {
    expect(scoreAttackCalm([flag("critical")])).toBe(0);
  });

  it("worst flag dominates — one critical + many info still ⇒ 0", () => {
    expect(
      scoreAttackCalm([flag("info"), flag("info"), flag("critical"), flag("info")])
    ).toBe(0);
  });
});

// ─── scoreFreshness ───────────────────────────────────────────────────────────

describe("scoreFreshness", () => {
  it("live (non-cached) ⇒ 1", () => {
    expect(scoreFreshness(envelope({ cached: false, simulated: false }))).toBe(1);
  });

  it("simulated ⇒ neutral 0.6", () => {
    expect(scoreFreshness(envelope({ simulated: true }))).toBe(0.6);
  });

  it("expired cache ⇒ 0.3", () => {
    const past = new Date("2025-01-01T00:00:00Z");
    const later = new Date("2025-01-02T00:00:00Z");
    const env = envelope({
      cached: true,
      cache_expires_at: past.toISOString(),
    });
    expect(scoreFreshness(env, later)).toBe(0.3);
  });

  it("fresh cache (full TTL remaining) ≈ 1", () => {
    const now = new Date("2025-01-01T00:00:00Z");
    const expires = new Date(now.getTime() + 10 * 60 * 1000);
    const env = envelope({
      cached: true,
      cache_expires_at: expires.toISOString(),
    });
    expect(scoreFreshness(env, now)).toBeCloseTo(1, 1);
  });
});

// ─── computeTrustAxes / radarSeverity / weakestAxis ───────────────────────────

describe("computeTrustAxes — integration", () => {
  it("pristine envelope ⇒ all axes >= 0.7, severity green", () => {
    const env = envelope({
      result: {
        rows: [],
        total_rows: 0,
        suppressed_row_count: 0,
        noise_metadata: {
          mechanism: "laplace",
          composition_method: "sequential",
          columns: { v: col({ signal_to_noise_ratio: 500, ci_half_width_95: 0.1 }) },
        },
      },
    });
    const axes = computeTrustAxes(env);
    expect(axes.signalStrength).toBeGreaterThan(0.9);
    expect(axes.ciTightness).toBeGreaterThan(0.9);
    expect(axes.attackCalm).toBe(1);
    expect(axes.freshness).toBe(1);
    expect(radarSeverity(axes)).toBe("green");
  });

  it("envelope with a critical attack flag ⇒ severity red", () => {
    const env = envelope({ attack_flags: [flag("critical")] });
    expect(radarSeverity(computeTrustAxes(env))).toBe("red");
  });

  it("weakestAxis identifies the lowest-scoring axis", () => {
    const env = envelope({
      result: {
        rows: [],
        total_rows: 0,
        suppressed_row_count: 0,
        noise_metadata: {
          mechanism: "laplace",
          composition_method: "sequential",
          // Low SNR dominates.
          columns: { v: col({ signal_to_noise_ratio: 0.1, ci_half_width_95: 0.1 }) },
        },
      },
    });
    expect(weakestAxis(computeTrustAxes(env))).toBe("signalStrength");
  });

  it("marks budget efficiency unavailable on first query of session", () => {
    const axes = computeTrustAxes(envelope(), []);
    expect(axes.unavailable.has("budgetEfficiency")).toBe(true);
    expect(axes.budgetEfficiency).toBe(0.5);
  });

  it("empty noise metadata ⇒ signal + ci axes unavailable", () => {
    const env = envelope({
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
    });
    const axes = computeTrustAxes(env);
    expect(axes.unavailable.has("signalStrength")).toBe(true);
    expect(axes.unavailable.has("ciTightness")).toBe(true);
  });
});
