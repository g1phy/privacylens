/**
 * Tests for lib/noiseSampling.ts — §13.2 Noise Sandbox.
 *
 * The sandbox is non-trivial because it has to be both *deterministic*
 * (so that React re-renders don't animate the cloud) and *statistically
 * defensible* (so the shape the analyst sees matches what the backend
 * says). These tests cover both:
 *   - splitmix32 + seedFrom are reproducible across calls.
 *   - sampleLaplace / sampleGaussian produce approximately the right
 *     standard deviations for their parameters.
 *   - sampleCloud is centred on the provided estimate, not on zero.
 *   - epsilonScale rescales σ as expected (σ ∝ 1/ε at fixed Δ).
 *   - Mechanism coercion + "is this supported?" predicates.
 */
import { describe, it, expect } from "vitest";
import {
  splitmix32,
  seedFrom,
  sampleLaplace,
  sampleGaussian,
  sampleCloud,
  toSandboxMechanism,
  isSandboxSupported,
} from "../../src/lib/noiseSampling";

// Standard deviation of an array — the obvious sample-sd, not
// Bessel-corrected. For large N the correction is negligible.
function sd(xs: number[]): number {
  const mean = xs.reduce((a, b) => a + b, 0) / xs.length;
  const v = xs.reduce((a, b) => a + (b - mean) ** 2, 0) / xs.length;
  return Math.sqrt(v);
}

function mean(xs: number[]): number {
  return xs.reduce((a, b) => a + b, 0) / xs.length;
}

describe("splitmix32 — determinism", () => {
  it("same seed produces same sequence", () => {
    const a = splitmix32(12345);
    const b = splitmix32(12345);
    const seqA = Array.from({ length: 10 }, () => a());
    const seqB = Array.from({ length: 10 }, () => b());
    expect(seqA).toEqual(seqB);
  });

  it("different seeds produce different sequences", () => {
    const a = splitmix32(12345);
    const b = splitmix32(67890);
    expect(a()).not.toBe(b());
  });

  it("outputs lie strictly in (0, 1)", () => {
    const rng = splitmix32(1);
    for (let i = 0; i < 1000; i++) {
      const v = rng();
      expect(v).toBeGreaterThan(0);
      expect(v).toBeLessThan(1);
    }
  });
});

describe("seedFrom", () => {
  it("is deterministic for fixed (label, reroll)", () => {
    expect(seedFrom("dept-A", 0)).toBe(seedFrom("dept-A", 0));
  });

  it("flips seed when reroll changes", () => {
    expect(seedFrom("dept-A", 0)).not.toBe(seedFrom("dept-A", 1));
  });

  it("different labels get different seeds", () => {
    expect(seedFrom("dept-A", 3)).not.toBe(seedFrom("dept-B", 3));
  });
});

describe("sampleLaplace", () => {
  it("scale 0 returns 0", () => {
    expect(sampleLaplace(splitmix32(1), 0)).toBe(0);
  });

  it("approximates Laplace(0, b) — sd ≈ b√2 over many samples", () => {
    const rng = splitmix32(42);
    const b = 5;
    const N = 20_000;
    const xs = Array.from({ length: N }, () => sampleLaplace(rng, b));
    // Theoretical sd of Laplace(0, b) is b·√2 ≈ 7.07 for b=5.
    const expected = b * Math.sqrt(2);
    expect(Math.abs(sd(xs) - expected)).toBeLessThan(0.3);
    expect(Math.abs(mean(xs))).toBeLessThan(0.3);
  });
});

describe("sampleGaussian", () => {
  it("sigma 0 returns 0", () => {
    expect(sampleGaussian(splitmix32(1), 0)).toBe(0);
  });

  it("approximates N(0, σ) — sd ≈ σ over many samples", () => {
    const rng = splitmix32(99);
    const sigma = 3;
    const N = 20_000;
    const xs = Array.from({ length: N }, () => sampleGaussian(rng, sigma));
    expect(Math.abs(sd(xs) - sigma)).toBeLessThan(0.15);
    expect(Math.abs(mean(xs))).toBeLessThan(0.15);
  });
});

describe("sampleCloud", () => {
  it("is deterministic under fixed reroll", () => {
    const req = {
      label: "dept-A",
      estimate: 100,
      noiseScale: 5,
      mechanism: "laplace" as const,
      count: 30,
      reroll: 0,
    };
    expect(sampleCloud(req)).toEqual(sampleCloud(req));
  });

  it("changes when reroll changes", () => {
    const a = sampleCloud({
      label: "a",
      estimate: 0,
      noiseScale: 5,
      mechanism: "laplace",
      count: 10,
      reroll: 0,
    });
    const b = sampleCloud({
      label: "a",
      estimate: 0,
      noiseScale: 5,
      mechanism: "laplace",
      count: 10,
      reroll: 1,
    });
    expect(a).not.toEqual(b);
  });

  it("returns an empty array when count<=0 or noiseScale<=0", () => {
    expect(
      sampleCloud({
        label: "a",
        estimate: 1,
        noiseScale: 5,
        mechanism: "laplace",
        count: 0,
        reroll: 0,
      })
    ).toEqual([]);
    expect(
      sampleCloud({
        label: "a",
        estimate: 1,
        noiseScale: 0,
        mechanism: "laplace",
        count: 5,
        reroll: 0,
      })
    ).toEqual([]);
  });

  it("is centred on the supplied estimate", () => {
    const xs = sampleCloud({
      label: "x",
      estimate: 100,
      noiseScale: 10,
      mechanism: "gaussian",
      count: 5000,
      reroll: 0,
    });
    expect(Math.abs(mean(xs) - 100)).toBeLessThan(1);
  });

  it("epsilonScale rescales σ — 0.5× ε roughly doubles the sd", () => {
    // σ ∝ 1/ε at fixed Δ, so halving ε doubles σ.
    const base = sampleCloud({
      label: "b",
      estimate: 0,
      noiseScale: 5,
      mechanism: "gaussian",
      count: 5000,
      reroll: 3,
      epsilonScale: 1,
    });
    const half = sampleCloud({
      label: "b",
      estimate: 0,
      noiseScale: 5,
      mechanism: "gaussian",
      count: 5000,
      reroll: 3,
      epsilonScale: 0.5,
    });
    const ratio = sd(half) / sd(base);
    // Expected ratio ≈ 2; allow a generous window for the 5000-sample
    // spread.
    expect(ratio).toBeGreaterThan(1.7);
    expect(ratio).toBeLessThan(2.3);
  });
});

describe("toSandboxMechanism", () => {
  it("coerces laplace / gaussian labels", () => {
    expect(toSandboxMechanism("laplace")).toBe("laplace");
    expect(toSandboxMechanism("Laplace")).toBe("laplace");
    expect(toSandboxMechanism("gaussian")).toBe("gaussian");
    expect(toSandboxMechanism("Gaussian-analytic")).toBe("gaussian");
  });

  it("returns null for unsupported mechanisms", () => {
    expect(toSandboxMechanism("exponential")).toBe(null);
    expect(toSandboxMechanism(null)).toBe(null);
    expect(toSandboxMechanism(undefined)).toBe(null);
  });
});

describe("isSandboxSupported", () => {
  it("true by default (additive)", () => {
    expect(isSandboxSupported(null)).toBe(true);
    expect(isSandboxSupported("additive")).toBe(true);
    expect(isSandboxSupported(undefined)).toBe(true);
  });

  it("false for range_bounded (exponential mechanism)", () => {
    expect(isSandboxSupported("range_bounded")).toBe(false);
  });
});
