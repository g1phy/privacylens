/**
 * Tests for lib/epsilonOracle.ts — the pure analysis helpers behind the
 * ε Oracle UI. The component wraps these; the logic is tested here so the
 * forecast is covered without DOM assertions.
 */
import { describe, it, expect } from "vitest";
import {
  analyzeForecast,
  ORACLE_TARGET_SNR,
  projectSnr,
  recommendEpsilonBin,
} from "../../src/lib/epsilonOracle";
import type { QueryResultEnvelope } from "../../../shared/types";

// ── Fixture builder ──────────────────────────────────────────────────────────

function makeEnvelope(overrides: {
  epsilon?: number;
  columns?: Record<
    string,
    {
      snr: number;
      dominates?: boolean;
      ci95?: number;
      mechanism?: "laplace" | "gaussian" | "exponential";
    }
  >;
  budgetRemaining?: number;
}): QueryResultEnvelope {
  const {
    epsilon = 1.0,
    columns = { count: { snr: 10, ci95: 3.0 } },
    budgetRemaining = 5.0,
  } = overrides;

  const colMap: Record<string, unknown> = {};
  for (const [name, c] of Object.entries(columns)) {
    colMap[name] = {
      noise_scale: 1.0,
      sensitivity: 1,
      mechanism: c.mechanism ?? "laplace",
      ci_half_width_68: (c.ci95 ?? 3.0) / 2,
      ci_half_width_95: c.ci95 ?? 3.0,
      ci_half_width_99: (c.ci95 ?? 3.0) * 1.5,
      signal_to_noise_ratio: c.snr,
      noise_dominates: c.dominates ?? false,
    };
  }

  const scope = {
    total: 10,
    consumed: 10 - budgetRemaining,
    remaining: budgetRemaining,
    reserved: 0,
  };
  return {
    query_id: "q-1",
    status: "completed",
    simulated: true,
    cached: false,
    cache_expires_at: null,
    result: {
      rows: [],
      total_rows: 0,
      suppressed_row_count: 0,
      noise_metadata: {
        mechanism: "laplace",
        composition_method: "sequential",
        columns: colMap as never,
      },
    },
    privacy_accounting: {
      requested_epsilon: epsilon,
      effective_epsilon: epsilon,
      epsilon_spent: epsilon,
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
      execution_time_ms: 5,
      rows_scanned: 100,
      sensitivity_computed: {},
      query_rewritten: false,
      outlier_records_excluded: 0,
    },
    simulation: null,
  };
}

// ── projectSnr ───────────────────────────────────────────────────────────────

describe("projectSnr", () => {
  it("doubling ε doubles the SNR (Laplace / Gaussian linear regime)", () => {
    expect(projectSnr(2.0, 1.0, 2.0)).toBeCloseTo(4.0, 6);
  });

  it("halving ε halves the SNR", () => {
    expect(projectSnr(2.0, 1.0, 0.5)).toBeCloseTo(1.0, 6);
  });

  it("non-finite current SNR passes through unchanged", () => {
    expect(projectSnr(Infinity, 1, 2)).toBe(Infinity);
  });

  it("zero or negative current ε is a no-op (defensive)", () => {
    expect(projectSnr(2, 0, 1)).toBe(2);
  });
});

// ── recommendEpsilonBin ──────────────────────────────────────────────────────

describe("recommendEpsilonBin", () => {
  it("returns null when current SNR already meets the target", () => {
    // SNR 5 at ε=1 already >= 3
    expect(recommendEpsilonBin(5, 1.0)).toBeNull();
  });

  it("picks the smallest bin that projects to target SNR", () => {
    // SNR 1 at ε=0.5 → need 3x ε. Smallest bin ≥ 1.5 is 2.0.
    expect(recommendEpsilonBin(1.0, 0.5)).toBe(2.0);
  });

  it("returns null if no bin in the catalogue helps", () => {
    // SNR 0.1 at ε=5 → need 150x ε; max bin is 10.
    expect(recommendEpsilonBin(0.1, 5.0)).toBeNull();
  });

  it("never recommends a bin lower than current ε", () => {
    // SNR 0.5 at ε=2 → need 12x ε → would need bin ≥ 24, none exists.
    expect(recommendEpsilonBin(0.5, 2.0)).toBeNull();
  });

  it("returns null for non-finite or non-positive SNR (defensive)", () => {
    expect(recommendEpsilonBin(0, 1)).toBeNull();
    expect(recommendEpsilonBin(Number.NaN, 1)).toBeNull();
  });
});

// ── analyzeForecast ──────────────────────────────────────────────────────────

describe("analyzeForecast", () => {
  it("sufficient verdict when all columns clear the target SNR", () => {
    const env = makeEnvelope({
      epsilon: 1,
      columns: { count: { snr: 10 } },
    });
    const f = analyzeForecast(env);
    expect(f.verdict).toBe("sufficient");
    expect(f.recommendedEpsilon).toBeNull();
    expect(f.noiseDominated).toBe(false);
  });

  it("increase_epsilon when worst column SNR < target", () => {
    const env = makeEnvelope({
      epsilon: 0.5,
      columns: {
        strong: { snr: 10 },
        weak: { snr: 1 }, // needs a bigger bin
      },
    });
    const f = analyzeForecast(env);
    expect(f.verdict).toBe("increase_epsilon");
    expect(f.worstSnr).toBe(1);
    expect(f.worstColumn).toBe("weak");
    expect(f.recommendedEpsilon).toBeGreaterThan(0.5);
  });

  it("noise_dominates flag surfaces on any dominated column", () => {
    const env = makeEnvelope({
      columns: {
        ok: { snr: 5 },
        bad: { snr: 0.2, dominates: true },
      },
    });
    const f = analyzeForecast(env);
    expect(f.noiseDominated).toBe(true);
    expect(f.verdict).toBe("increase_epsilon");
  });

  it("over_budget beats everything else", () => {
    const env = makeEnvelope({
      epsilon: 10,
      budgetRemaining: 0.5,
      columns: { count: { snr: 100 } }, // would otherwise be sufficient
    });
    const f = analyzeForecast(env);
    expect(f.verdict).toBe("over_budget");
  });

  it("insufficient_data when simulation has no numeric columns", () => {
    const env = makeEnvelope({ columns: {} });
    const f = analyzeForecast(env);
    expect(f.verdict).toBe("insufficient_data");
    expect(f.worstCi95).toBeNull();
    expect(f.worstColumn).toBeNull();
  });

  it("budget impact is effective_epsilon / remaining", () => {
    const env = makeEnvelope({
      epsilon: 1.0,
      budgetRemaining: 4.0,
      columns: { count: { snr: 10 } },
    });
    const f = analyzeForecast(env);
    expect(f.budgetImpactPct).toBeCloseTo(0.25, 6);
  });

  it("surface worst CI half-width from the noisiest column", () => {
    const env = makeEnvelope({
      columns: {
        narrow: { snr: 10, ci95: 1.0 },
        wide: { snr: 0.5, ci95: 42.0 },
      },
    });
    const f = analyzeForecast(env);
    expect(f.worstColumn).toBe("wide");
    expect(f.worstCi95).toBe(42.0);
  });

  it("recommended bin, when returned, clears the target SNR at that bin", () => {
    const env = makeEnvelope({
      epsilon: 0.5,
      columns: { count: { snr: 1 } },
    });
    const f = analyzeForecast(env);
    expect(f.recommendedEpsilon).not.toBeNull();
    const projected = projectSnr(f.worstSnr, f.effectiveEpsilon, f.recommendedEpsilon!);
    expect(projected).toBeGreaterThanOrEqual(ORACLE_TARGET_SNR);
  });
});
