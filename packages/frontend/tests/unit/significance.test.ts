/**
 * Tests for lib/significance.ts — posterior P(μ_A > μ_B) for DP estimates.
 *
 * We test the math primitives first (closed-form CDFs at boundary /
 * sanity points), then the wrapper `computeSignificance` (mechanism
 * dispatch, range-bounded fallback, verdict bucketing).
 */
import { describe, it, expect } from "vitest";
import type { ColumnNoiseMetadata } from "../../../shared/types";
import {
  computeSignificance,
  gaussianDiffCDF,
  laplaceDiffCDF,
  normalCDF,
  verdictFromProbability,
} from "../../src/lib/significance";

// ── Fixture ──────────────────────────────────────────────────────────────────

function meta(
  mechanism: ColumnNoiseMetadata["mechanism"],
  noiseScale: number,
  overrides: Partial<ColumnNoiseMetadata> = {}
): ColumnNoiseMetadata {
  return {
    noise_scale: noiseScale,
    sensitivity: 1,
    mechanism,
    ci_half_width_68: noiseScale,
    ci_half_width_95: noiseScale * 3,
    ci_half_width_99: noiseScale * 4.6,
    signal_to_noise_ratio: 10,
    noise_dominates: false,
    ...overrides,
  };
}

// ── normalCDF ────────────────────────────────────────────────────────────────

describe("normalCDF", () => {
  it("Φ(0) = 0.5", () => {
    expect(normalCDF(0)).toBeCloseTo(0.5, 5);
  });

  it("Φ(1.96) ≈ 0.975 (upper 95% critical value)", () => {
    expect(normalCDF(1.96)).toBeCloseTo(0.975, 3);
  });

  it("Φ(-z) + Φ(z) = 1 (symmetry)", () => {
    for (const z of [0.3, 0.5, 1.0, 2.5]) {
      expect(normalCDF(z) + normalCDF(-z)).toBeCloseTo(1, 6);
    }
  });

  it("tails match expectation", () => {
    expect(normalCDF(-3)).toBeLessThan(0.002);
    expect(normalCDF(3)).toBeGreaterThan(0.998);
  });
});

// ── gaussianDiffCDF ──────────────────────────────────────────────────────────

describe("gaussianDiffCDF", () => {
  it("F(0, σ) = 0.5", () => {
    expect(gaussianDiffCDF(0, 5)).toBeCloseTo(0.5, 6);
  });

  it("symmetric around 0: F(z) + F(-z) = 1", () => {
    for (const z of [1, 2, 5, 10]) {
      expect(gaussianDiffCDF(z, 3) + gaussianDiffCDF(-z, 3)).toBeCloseTo(1, 6);
    }
  });

  it("F(σ√2, σ) = Φ(1) ≈ 0.8413", () => {
    const sigma = 7;
    expect(gaussianDiffCDF(sigma * Math.SQRT2, sigma)).toBeCloseTo(
      normalCDF(1),
      6
    );
  });

  it("defensive: returns a valid CDF for σ = 0", () => {
    expect(gaussianDiffCDF(1, 0)).toBe(1);
    expect(gaussianDiffCDF(-1, 0)).toBe(0);
  });
});

// ── laplaceDiffCDF ───────────────────────────────────────────────────────────

describe("laplaceDiffCDF", () => {
  it("F(0, b) = 0.5 — symmetry at origin", () => {
    expect(laplaceDiffCDF(0, 2)).toBeCloseTo(0.5, 10);
  });

  it("symmetric around 0: F(z) + F(-z) = 1", () => {
    for (const z of [0.5, 1, 2, 5, 15]) {
      expect(laplaceDiffCDF(z, 2) + laplaceDiffCDF(-z, 2)).toBeCloseTo(1, 10);
    }
  });

  it("asymptotic limits: F(-∞) → 0, F(+∞) → 1", () => {
    expect(laplaceDiffCDF(1000, 1)).toBeGreaterThan(0.9999);
    expect(laplaceDiffCDF(-1000, 1)).toBeLessThan(1e-4);
  });

  it("closed-form check: F(b, b) = 1 - (3/4)e^{-1} ≈ 0.72413", () => {
    // From F(z≥0) = 1 - ¼·(2 + z/b)·exp(−z/b); at z=b gives 1 - 0.75 * e^{-1}
    const expected = 1 - 0.75 * Math.exp(-1);
    expect(laplaceDiffCDF(5, 5)).toBeCloseTo(expected, 10);
    expect(laplaceDiffCDF(3, 3)).toBeCloseTo(expected, 10);
  });

  it("closed-form check: F(-b, b) = (3/4)e^{-1} ≈ 0.27587", () => {
    const expected = 0.75 * Math.exp(-1);
    expect(laplaceDiffCDF(-4, 4)).toBeCloseTo(expected, 10);
  });

  it("monotone increasing in z", () => {
    let prev = -Infinity;
    for (let z = -5; z <= 5; z += 0.5) {
      const v = laplaceDiffCDF(z, 2);
      expect(v).toBeGreaterThan(prev);
      prev = v;
    }
  });

  it("laplace tails are heavier than gaussian at the same noise scale", () => {
    // Same "scale" value, z far in the tail — Laplace tail > Gaussian tail.
    // This is the UX point the inspector exists to surface.
    const b = 3;
    const sigma = 3;
    const z = 10;
    const lapTail = 1 - laplaceDiffCDF(z, b);
    const gausTail = 1 - gaussianDiffCDF(z, sigma);
    expect(lapTail).toBeGreaterThan(gausTail);
  });
});

// ── verdictFromProbability ───────────────────────────────────────────────────

describe("verdictFromProbability", () => {
  it("maps ≥ 0.95 → likely_greater", () => {
    expect(verdictFromProbability(0.96)).toBe("likely_greater");
    expect(verdictFromProbability(0.999)).toBe("likely_greater");
  });

  it("maps (0.7, 0.95) → leaning_greater", () => {
    expect(verdictFromProbability(0.8)).toBe("leaning_greater");
  });

  it("maps [0.3, 0.7] → inconclusive", () => {
    expect(verdictFromProbability(0.5)).toBe("inconclusive");
    expect(verdictFromProbability(0.31)).toBe("inconclusive");
  });

  it("maps ≤ 0.05 → likely_lesser", () => {
    expect(verdictFromProbability(0.01)).toBe("likely_lesser");
  });

  it("maps NaN → indistinguishable", () => {
    expect(verdictFromProbability(Number.NaN)).toBe("indistinguishable");
  });
});

// ── computeSignificance ──────────────────────────────────────────────────────

describe("computeSignificance", () => {
  it("Laplace path: A=B → p = 0.5, verdict inconclusive", () => {
    const r = computeSignificance({
      estimateA: 100,
      estimateB: 100,
      meta: meta("laplace", 5),
    });
    expect(r.probAGreaterB).toBeCloseTo(0.5, 6);
    expect(r.verdict).toBe("inconclusive");
    expect(r.mechanism).toBe("laplace");
  });

  it("Gaussian path: A - B = 2σ → p = Φ(√2) ≈ 0.921", () => {
    const r = computeSignificance({
      estimateA: 110,
      estimateB: 100, // diff = 10 = 2*sigma
      meta: meta("gaussian", 5),
    });
    expect(r.probAGreaterB).toBeCloseTo(normalCDF(Math.SQRT2), 4);
    expect(r.mechanism).toBe("gaussian");
  });

  it("very large positive gap → likely_greater", () => {
    const r = computeSignificance({
      estimateA: 1000,
      estimateB: 100,
      meta: meta("laplace", 2),
    });
    expect(r.verdict).toBe("likely_greater");
    expect(r.probAGreaterB).toBeGreaterThan(0.999);
  });

  it("very large negative gap → likely_lesser", () => {
    const r = computeSignificance({
      estimateA: 100,
      estimateB: 1000,
      meta: meta("laplace", 2),
    });
    expect(r.verdict).toBe("likely_lesser");
    expect(r.probAGreaterB).toBeLessThan(0.001);
  });

  it("exponential mechanism → indistinguishable + explainer", () => {
    const r = computeSignificance({
      estimateA: 50,
      estimateB: 10,
      meta: meta("exponential", 5, { uncertainty_type: "range_bounded" }),
    });
    expect(r.verdict).toBe("indistinguishable");
    expect(r.probAGreaterB).toBeNaN();
    expect(r.fallbackReason).toMatch(/exponential/i);
  });

  it("range_bounded uncertainty on any mechanism → indistinguishable", () => {
    const r = computeSignificance({
      estimateA: 50,
      estimateB: 10,
      meta: meta("laplace", 5, { uncertainty_type: "range_bounded" }),
    });
    expect(r.verdict).toBe("indistinguishable");
  });

  it("zero noise scale → indistinguishable (defensive)", () => {
    const r = computeSignificance({
      estimateA: 100,
      estimateB: 50,
      meta: meta("laplace", 0),
    });
    expect(r.verdict).toBe("indistinguishable");
  });

  it("probability is clamped away from exact {0, 1} for rendering safety", () => {
    const r = computeSignificance({
      estimateA: 1e12,
      estimateB: 0,
      meta: meta("laplace", 1),
    });
    expect(r.probAGreaterB).toBeLessThan(1);
    expect(r.probAGreaterB).toBeGreaterThan(0);
  });

  it("observedDiff is A minus B, signed", () => {
    const r = computeSignificance({
      estimateA: 30,
      estimateB: 80,
      meta: meta("laplace", 5),
    });
    expect(r.observedDiff).toBe(-50);
  });
});
