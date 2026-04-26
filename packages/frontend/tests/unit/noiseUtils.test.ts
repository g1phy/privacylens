import { describe, it, expect } from "vitest";
import { rowCI68, rowCI95, rowCI99 } from "../../src/lib/noiseUtils";
import type { ColumnNoiseMetadata } from "../../../shared/types";

// ─── Fixture ──────────────────────────────────────────────────────────────────

function makeMeta(
  ci68: number,
  ci95: number,
  ci99: number,
  overrides: Partial<ColumnNoiseMetadata> = {}
): ColumnNoiseMetadata {
  return {
    noise_scale: ci95 / 2.996,  // back-compute for reference
    sensitivity: 1,
    mechanism: "laplace",
    ci_half_width_68: ci68,
    ci_half_width_95: ci95,
    ci_half_width_99: ci99,
    signal_to_noise_ratio: 100,
    noise_dominates: false,
    ...overrides,
  };
}

const SALARY_META = makeMeta(36.47, 95.73, 147.22);

// ─── rowCI95 — required contract test ─────────────────────────────────────────

describe("rowCI95", () => {
  it("required: rowCI95(127450, {ci_half_width_95: 95.73}) → [127354.27, 127545.73]", () => {
    const [lo, hi] = rowCI95(127450, SALARY_META);
    expect(lo).toBeCloseTo(127354.27, 2);
    expect(hi).toBeCloseTo(127545.73, 2);
  });

  it("returns [estimate - half, estimate + half]", () => {
    const meta = makeMeta(1, 10, 20);
    expect(rowCI95(100, meta)).toEqual([90, 110]);
    expect(rowCI95(200, meta)).toEqual([190, 210]);
  });

  it("CI differs across rows because estimate differs — never reused globally", () => {
    const meta = makeMeta(1, 10, 20);
    const [lo1, hi1] = rowCI95(100, meta);
    const [lo2, hi2] = rowCI95(250, meta);
    // Same half-width, different estimate → different bounds
    expect(lo1).not.toBe(lo2);
    expect(hi1).not.toBe(hi2);
    expect(hi1 - lo1).toBeCloseTo(hi2 - lo2);   // widths are the same
    expect(lo2 - lo1).toBeCloseTo(150);           // offset matches estimate diff
  });

  it("works at estimate = 0", () => {
    const meta = makeMeta(1, 5, 10);
    expect(rowCI95(0, meta)).toEqual([-5, 5]);
  });

  it("works with negative estimates", () => {
    const meta = makeMeta(1, 5, 10);
    expect(rowCI95(-50, meta)).toEqual([-55, -45]);
  });
});

// ─── rowCI68 ──────────────────────────────────────────────────────────────────

describe("rowCI68", () => {
  it("uses ci_half_width_68 only", () => {
    const meta = makeMeta(36.47, 95.73, 147.22);
    const [lo, hi] = rowCI68(127450, meta);
    expect(lo).toBeCloseTo(127450 - 36.47, 2);
    expect(hi).toBeCloseTo(127450 + 36.47, 2);
  });

  it("is narrower than 95% CI for the same row", () => {
    const meta = makeMeta(36.47, 95.73, 147.22);
    const [lo68, hi68] = rowCI68(127450, meta);
    const [lo95, hi95] = rowCI95(127450, meta);
    expect(hi68 - lo68).toBeLessThan(hi95 - lo95);
  });

  it("differs across rows", () => {
    const meta = makeMeta(10, 20, 30);
    const ci1 = rowCI68(100, meta);
    const ci2 = rowCI68(500, meta);
    expect(ci1[0]).not.toBe(ci2[0]);
    expect(ci1[1]).not.toBe(ci2[1]);
  });
});

// ─── rowCI99 ──────────────────────────────────────────────────────────────────

describe("rowCI99", () => {
  it("uses ci_half_width_99 only", () => {
    const meta = makeMeta(36.47, 95.73, 147.22);
    const [lo, hi] = rowCI99(127450, meta);
    expect(lo).toBeCloseTo(127450 - 147.22, 2);
    expect(hi).toBeCloseTo(127450 + 147.22, 2);
  });

  it("is wider than 95% CI for the same row", () => {
    const meta = makeMeta(36.47, 95.73, 147.22);
    const [lo99, hi99] = rowCI99(127450, meta);
    const [lo95, hi95] = rowCI95(127450, meta);
    expect(hi99 - lo99).toBeGreaterThan(hi95 - lo95);
  });

  it("differs across rows", () => {
    const meta = makeMeta(10, 20, 30);
    const ci1 = rowCI99(100, meta);
    const ci2 = rowCI99(999, meta);
    expect(ci1[0]).not.toBe(ci2[0]);
  });
});

// ─── Ordering guarantee ───────────────────────────────────────────────────────

describe("CI ordering", () => {
  it("68% ⊂ 95% ⊂ 99% (nested intervals) for the same estimate", () => {
    const meta = makeMeta(10, 25, 40);
    const estimate = 200;
    const [lo68, hi68] = rowCI68(estimate, meta);
    const [lo95, hi95] = rowCI95(estimate, meta);
    const [lo99, hi99] = rowCI99(estimate, meta);

    // Lower bounds: 99% < 95% < 68% (further left = wider interval)
    expect(lo99).toBeLessThan(lo95);
    expect(lo95).toBeLessThan(lo68);

    // Upper bounds: 68% < 95% < 99% (further right = wider interval)
    expect(hi68).toBeLessThan(hi95);
    expect(hi95).toBeLessThan(hi99);
  });
});
