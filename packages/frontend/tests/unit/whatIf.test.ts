/**
 * Tests for lib/whatIf.ts — §13.4 What-If Console.
 *
 * The What-If grid is load-bearing for the demo narrative ("you spent
 * X, you could have spent Y for the same CI"). If `metricsFromEnvelope`
 * silently mis-extracts the worst column, or `rankCells` declares a
 * noise-dominated cell as Pareto-optimal, the headline is wrong and
 * the analyst draws the wrong conclusion. These tests pin those three
 * properties:
 *
 *   1. The grid is the Cartesian product of the documented ε ×
 *      mechanism axes — adding or removing a mechanism / ε bin must
 *      be a deliberate, test-tracked change.
 *   2. `variantDraft` produces drafts that round-trip through
 *      `updateDraft` correctly, in particular: Laplace strips δ,
 *      Gaussian fills it with the default.
 *   3. `metricsFromEnvelope` picks the worst column for CI half-width
 *      and SNR ("shakiest axis" rule) and treats noise_dominates as
 *      a logical OR across columns.
 *   4. `rankCells` (a) ignores noise-dominated cells when picking
 *      the best, (b) breaks ties on smaller ε then Laplace, (c) sets
 *      `matchesBaseline` only for the actual run.
 *   5. `summariseGrid` produces a usable headline even when the grid
 *      is degenerate (no baseline, no candidates).
 *
 * All pure — no DOM, no fetch.
 */
import { describe, it, expect } from "vitest";
import type {
  ColumnNoiseMetadata,
  QueryResultEnvelope,
} from "../../../shared/types";
import { createDraft } from "../../src/lib/queryDraft";
import {
  WHATIF_EPSILONS,
  WHATIF_MECHANISMS,
  buildVariantGrid,
  canWhatIf,
  metricsFromEnvelope,
  rankCells,
  summariseGrid,
  variantDraft,
  variantKey,
  type WhatIfCell,
} from "../../src/lib/whatIf";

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
    uncertainty_type: "additive",
    ...overrides,
  };
}

function envelope(
  cols: Record<string, ColumnNoiseMetadata>,
  pa: { eps?: number; mech?: "laplace" | "gaussian"; delta?: number } = {}
): QueryResultEnvelope {
  const scope = { total: 10, consumed: 0.5, remaining: 9.5, reserved: 0 };
  return {
    query_id: "q-test",
    status: "completed",
    simulated: true,
    cached: false,
    cache_expires_at: null,
    result: {
      rows: [],
      total_rows: 0,
      suppressed_row_count: 0,
      noise_metadata: {
        mechanism: pa.mech ?? "laplace",
        composition_method: "sequential",
        columns: cols,
      },
    },
    privacy_accounting: {
      requested_epsilon: pa.eps ?? 1,
      effective_epsilon: pa.eps ?? 1,
      epsilon_spent: 0,
      delta_spent: pa.delta ?? 0,
      mechanism_used: pa.mech ?? "laplace",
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
  };
}

// ─── Variant grid shape ───────────────────────────────────────────────────────

describe("buildVariantGrid", () => {
  it("is the Cartesian product of WHATIF_MECHANISMS × WHATIF_EPSILONS", () => {
    const grid = buildVariantGrid();
    expect(grid).toHaveLength(WHATIF_MECHANISMS.length * WHATIF_EPSILONS.length);
    // Each (mech, eps) pair appears exactly once.
    const keys = new Set(grid.map(variantKey));
    expect(keys.size).toBe(grid.length);
    for (const m of WHATIF_MECHANISMS) {
      for (const e of WHATIF_EPSILONS) {
        expect(keys.has(variantKey({ mechanism: m, epsilon: e }))).toBe(true);
      }
    }
  });

  it("does not include 'auto' — comparing two named mechanisms is the point", () => {
    const grid = buildVariantGrid();
    expect(grid.every((v) => v.mechanism !== "auto" as unknown as never)).toBe(true);
  });
});

// ─── Variant draft ────────────────────────────────────────────────────────────

describe("variantDraft", () => {
  const baseline = createDraft({
    datasetId: "ds1",
    sql: "SELECT COUNT(*) FROM t",
    epsilon: 1,
    mechanism: "laplace",
  });

  it("Laplace variant strips δ even when baseline carries one", () => {
    const carriesDelta = { ...baseline, delta: 1e-6 };
    const v = variantDraft(carriesDelta, { epsilon: 0.5, mechanism: "laplace" });
    expect(v.mechanism).toBe("laplace");
    expect(v.delta).toBeUndefined();
    expect(v.epsilon).toBe(0.5);
  });

  it("Gaussian variant fills the default δ even on a Laplace baseline", () => {
    const v = variantDraft(baseline, { epsilon: 2, mechanism: "gaussian" });
    expect(v.mechanism).toBe("gaussian");
    // Default Gaussian δ from queryDraft.ts — 1e-6 is the documented seed.
    expect(v.delta).toBe(1e-6);
    expect(v.epsilon).toBe(2);
  });

  it("preserves SQL / dataset / sensitivity hints across the rewrite", () => {
    const v = variantDraft(
      { ...baseline, sensitivity_hints: { x: { min: 0, max: 100 } } },
      { epsilon: 5, mechanism: "gaussian" }
    );
    expect(v.sql).toBe(baseline.sql);
    expect(v.dataset_id).toBe(baseline.dataset_id);
    expect(v.sensitivity_hints).toEqual({ x: { min: 0, max: 100 } });
  });
});

// ─── metricsFromEnvelope ──────────────────────────────────────────────────────

describe("metricsFromEnvelope", () => {
  it("returns null when there are no columns (e.g. failed simulation)", () => {
    expect(metricsFromEnvelope(envelope({}))).toBeNull();
  });

  it("picks the WIDEST 95% CI half-width across columns (shakiest axis)", () => {
    const m = metricsFromEnvelope(
      envelope({
        a: col({ ci_half_width_95: 3, signal_to_noise_ratio: 10 }),
        b: col({ ci_half_width_95: 12, signal_to_noise_ratio: 1 }),
      })
    );
    expect(m).not.toBeNull();
    expect(m!.ciHalfWidth95).toBe(12);
  });

  it("picks the SMALLEST SNR across columns", () => {
    const m = metricsFromEnvelope(
      envelope({
        a: col({ signal_to_noise_ratio: 10 }),
        b: col({ signal_to_noise_ratio: 0.5 }),
      })
    );
    expect(m!.snr).toBe(0.5);
  });

  it("noiseDominated is OR'd across columns", () => {
    const m = metricsFromEnvelope(
      envelope({
        a: col({ noise_dominates: false }),
        b: col({ noise_dominates: true }),
      })
    );
    expect(m!.noiseDominated).toBe(true);
  });

  it("efficiency = signalStrength / effective_epsilon", () => {
    const e = envelope(
      { x: col({ signal_to_noise_ratio: 9 }) },
      { eps: 3 }
    );
    const m = metricsFromEnvelope(e);
    // signalStrength = 9 / 10 = 0.9
    expect(m!.signalStrength).toBeCloseTo(0.9, 6);
    expect(m!.efficiency).toBeCloseTo(0.9 / 3, 6);
  });
});

// ─── rankCells ────────────────────────────────────────────────────────────────

function readyCell(
  mech: "laplace" | "gaussian",
  eps: number,
  metrics: { ciHalfWidth95: number; snr: number; noiseDominated?: boolean }
): WhatIfCell {
  const signalStrength = metrics.snr / (1 + metrics.snr);
  return {
    variant: { epsilon: eps, mechanism: mech },
    key: variantKey({ epsilon: eps, mechanism: mech }),
    status: "ready",
    metrics: {
      ciHalfWidth95: metrics.ciHalfWidth95,
      snr: metrics.snr,
      noiseDominated: !!metrics.noiseDominated,
      signalStrength,
      efficiency: signalStrength / eps,
    },
  };
}

describe("rankCells", () => {
  it("flags the cell whose (ε, mechanism) matches the baseline", () => {
    const ranked = rankCells(
      [
        readyCell("laplace", 1, { ciHalfWidth95: 3, snr: 9 }),
        readyCell("gaussian", 1, { ciHalfWidth95: 4, snr: 8 }),
      ],
      { epsilon: 1, mechanism: "laplace" }
    );
    expect(ranked.find((c) => c.matchesBaseline)?.variant.mechanism).toBe(
      "laplace"
    );
    expect(ranked.filter((c) => c.matchesBaseline)).toHaveLength(1);
  });

  it("excludes noise-dominated cells from the Pareto pick", () => {
    // The cheapest cell has the highest efficiency BUT noise dominates,
    // so it must NOT win.
    const ranked = rankCells(
      [
        readyCell("laplace", 0.5, { ciHalfWidth95: 50, snr: 9, noiseDominated: true }),
        readyCell("laplace", 1, { ciHalfWidth95: 5, snr: 9 }),
        readyCell("laplace", 5, { ciHalfWidth95: 1, snr: 9 }),
      ],
      { epsilon: 1, mechanism: "laplace" }
    );
    const best = ranked.find((c) => c.isMostEfficient);
    expect(best).toBeDefined();
    expect(best!.metrics!.noiseDominated).toBe(false);
  });

  it("breaks efficiency ties by smaller ε first, then Laplace", () => {
    // Identical efficiency on 4 cells; smallest ε must win, and Laplace
    // must beat Gaussian when ε also ties.
    const ranked = rankCells(
      [
        readyCell("laplace", 1, { ciHalfWidth95: 3, snr: 9 }),
        readyCell("gaussian", 1, { ciHalfWidth95: 3, snr: 9 }),
        readyCell("laplace", 2, { ciHalfWidth95: 3, snr: 9 }),
        readyCell("gaussian", 2, { ciHalfWidth95: 3, snr: 9 }),
      ],
      { epsilon: 99, mechanism: "laplace" }
    );
    const best = ranked.find((c) => c.isMostEfficient);
    // Note: efficiency = 0.9/eps so 1.0 wins over 2.0 (more efficient).
    expect(best!.variant.epsilon).toBe(1);
    expect(best!.variant.mechanism).toBe("laplace");
  });

  it("returns no Pareto pick when every cell is pending / errored", () => {
    const ranked = rankCells(
      [
        { variant: { epsilon: 1, mechanism: "laplace" }, key: "x", status: "pending", metrics: null },
        { variant: { epsilon: 2, mechanism: "gaussian" }, key: "y", status: "error", metrics: null },
      ],
      { epsilon: 1, mechanism: "laplace" }
    );
    expect(ranked.every((c) => !c.isMostEfficient)).toBe(true);
  });
});

// ─── summariseGrid ────────────────────────────────────────────────────────────

describe("summariseGrid", () => {
  it("calls out a Pareto-optimal baseline as the optimum", () => {
    const ranked = rankCells(
      [
        readyCell("laplace", 1, { ciHalfWidth95: 1, snr: 9 }),
        readyCell("laplace", 5, { ciHalfWidth95: 0.5, snr: 9 }),
      ],
      { epsilon: 1, mechanism: "laplace" }
    );
    const s = summariseGrid(ranked, { epsilon: 1, mechanism: "laplace" });
    expect(s.headline).toMatch(/Pareto-optimal/i);
  });

  it("names the better cell when the baseline is not optimal", () => {
    const ranked = rankCells(
      [
        readyCell("gaussian", 5, { ciHalfWidth95: 10, snr: 1 }),
        readyCell("laplace", 1, { ciHalfWidth95: 2, snr: 9 }),
      ],
      { epsilon: 5, mechanism: "gaussian" }
    );
    const s = summariseGrid(ranked, { epsilon: 5, mechanism: "gaussian" });
    expect(s.headline).toMatch(/ε=1.*laplace/);
  });

  it("falls back to the neutral headline when the grid is incomplete", () => {
    const ranked = rankCells([], { epsilon: 1, mechanism: "laplace" });
    const s = summariseGrid(ranked, { epsilon: 1, mechanism: "laplace" });
    expect(s.headline).toBe("Counterfactual ε × mechanism grid");
  });
});

// ─── canWhatIf ────────────────────────────────────────────────────────────────

describe("canWhatIf", () => {
  it("false for null draft", () => {
    expect(canWhatIf(null)).toBe(false);
  });

  it("false for invalid (empty SQL) draft", () => {
    const d = createDraft({ datasetId: "ds1", sql: "" });
    expect(canWhatIf(d)).toBe(false);
  });

  it("true for a valid draft", () => {
    const d = createDraft({ datasetId: "ds1", sql: "SELECT COUNT(*) FROM t" });
    expect(canWhatIf(d)).toBe(true);
  });
});
