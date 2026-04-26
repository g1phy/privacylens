import { describe, it, expect } from "vitest";
import { buildChartData, pickDefaultColumn } from "../../src/lib/chartData";
import type {
  QueryResultEnvelope,
  QueryResult,
  ResultRow,
  ColumnNoiseMetadata,
  NoiseMetadata,
  PrivacyAccounting,
  BudgetSnapshot,
  QueryMetadata,
} from "../../../shared/types";

// ─── Fixtures ─────────────────────────────────────────────────────────────────

function makeColMeta(
  noise_scale: number,
  overrides: Partial<ColumnNoiseMetadata> = {}
): ColumnNoiseMetadata {
  return {
    noise_scale,
    sensitivity: 1,
    mechanism: "laplace",
    ci_half_width_68: noise_scale * 1.139,
    ci_half_width_95: noise_scale * 2.996,
    ci_half_width_99: noise_scale * 4.605,
    signal_to_noise_ratio: 100 / noise_scale,
    noise_dominates: noise_scale > 100,
    ...overrides,
  };
}

function makeRow(
  groupKey: Record<string, string | number>,
  values: Record<string, number | null>,
  suppressed = false,
  noiseLevel: ResultRow["noise_level"] = "low"
): ResultRow {
  return {
    group_key: groupKey,
    values,
    suppressed,
    suppression_reason: suppressed ? "low_count" : null,
    noise_level: noiseLevel,
  };
}

function makeEnvelope(result: QueryResult): QueryResultEnvelope {
  const budget: BudgetSnapshot = {
    global: { total: 10, consumed: 1, remaining: 9, reserved: 0 },
    datasets: [],
    budget_exhausted: false,
  };
  const accounting: PrivacyAccounting = {
    requested_epsilon: 1.0,
    effective_epsilon: 1.0,
    epsilon_spent: 1.0,
    delta_spent: 0,
    mechanism_used: "laplace",
    composition_method: "sequential",
    from_cache: false,
  };
  const meta: QueryMetadata = {
    execution_time_ms: 10,
    rows_scanned: 1000,
    sensitivity_computed: {},
    query_rewritten: false,
    outlier_records_excluded: 0,
  };
  return {
    query_id: "test-id",
    status: "completed",
    simulated: false,
    cached: false,
    cache_expires_at: null,
    result,
    privacy_accounting: accounting,
    budget,
    attack_flags: [],
    query_metadata: meta,
    simulation: null,
  };
}

function makeResult(
  rows: ResultRow[],
  noiseMeta: NoiseMetadata
): QueryResult {
  return {
    rows,
    total_rows: rows.length,
    suppressed_row_count: rows.filter((r) => r.suppressed).length,
    noise_metadata: noiseMeta,
  };
}

const AVG_SALARY_META = makeColMeta(31.95);
const NOISE_META: NoiseMetadata = {
  mechanism: "laplace",
  composition_method: "sequential",
  columns: { avg_salary: AVG_SALARY_META },
};

// ─── buildChartData — grouped result ──────────────────────────────────────────

describe("buildChartData — grouped result", () => {
  const rows = [
    makeRow({ department: "Engineering" }, { avg_salary: 127450 }),
    makeRow({ department: "Marketing" }, { avg_salary: 89230 }),
    makeRow({ department: "HR" }, { avg_salary: 71840 }),
  ];
  const result = makeResult(rows, NOISE_META);
  const envelope = makeEnvelope(result);
  const points = buildChartData(envelope, "avg_salary");

  it("returns one point per row", () => {
    expect(points).toHaveLength(3);
  });

  it("labels come from group_key values", () => {
    expect(points[0].label).toBe("Engineering");
    expect(points[1].label).toBe("Marketing");
    expect(points[2].label).toBe("HR");
  });

  it("estimates match row values", () => {
    expect(points[0].estimate).toBe(127450);
    expect(points[1].estimate).toBe(89230);
    expect(points[2].estimate).toBe(71840);
  });

  it("CI bounds differ across rows (not globally reused)", () => {
    // Each row has a different estimate, so bounds must differ
    expect(points[0].ci95[0]).not.toBe(points[1].ci95[0]);
    expect(points[0].ci95[1]).not.toBe(points[1].ci95[1]);
    expect(points[1].ci95[0]).not.toBe(points[2].ci95[0]);
  });

  it("ci95 is [estimate - ci_half_width_95, estimate + ci_half_width_95]", () => {
    const hw = AVG_SALARY_META.ci_half_width_95;
    expect(points[0].ci95[0]).toBeCloseTo(127450 - hw, 4);
    expect(points[0].ci95[1]).toBeCloseTo(127450 + hw, 4);
    expect(points[1].ci95[0]).toBeCloseTo(89230 - hw, 4);
    expect(points[1].ci95[1]).toBeCloseTo(89230 + hw, 4);
  });

  it("ci68 width < ci95 width < ci99 width for every row", () => {
    for (const p of points) {
      const w68 = p.ci68[1] - p.ci68[0];
      const w95 = p.ci95[1] - p.ci95[0];
      const w99 = p.ci99[1] - p.ci99[0];
      expect(w68).toBeLessThan(w95);
      expect(w95).toBeLessThan(w99);
    }
  });

  it("snr and noiseDominates come from column metadata, not row", () => {
    // All rows share the same column metadata, so these are the same
    for (const p of points) {
      expect(p.snr).toBeCloseTo(AVG_SALARY_META.signal_to_noise_ratio, 4);
      expect(p.noiseDominates).toBe(false);
    }
  });
});

// ─── buildChartData — suppression handling ────────────────────────────────────

describe("buildChartData — suppression", () => {
  const rows = [
    makeRow({ department: "Engineering" }, { avg_salary: 127450 }),
    makeRow({ department: "Design" }, { avg_salary: null }, true),
  ];
  const result = makeResult(rows, NOISE_META);
  const points = buildChartData(makeEnvelope(result), "avg_salary");

  it("suppressed row has suppressed=true", () => {
    expect(points[1].suppressed).toBe(true);
  });

  it("suppressed row estimate is 0", () => {
    expect(points[1].estimate).toBe(0);
  });

  it("suppressed row CI bounds are all [0, 0]", () => {
    expect(points[1].ci68).toEqual([0, 0]);
    expect(points[1].ci95).toEqual([0, 0]);
    expect(points[1].ci99).toEqual([0, 0]);
  });

  it("suppressed row preserves suppressionReason", () => {
    expect(points[1].suppressionReason).toBe("low_count");
  });

  it("non-suppressed row is unaffected", () => {
    expect(points[0].suppressed).toBe(false);
    expect(points[0].estimate).toBe(127450);
  });
});

// ─── buildChartData — edge cases ──────────────────────────────────────────────

describe("buildChartData — empty result", () => {
  it("returns [] when result is null", () => {
    const envelope = makeEnvelope(makeResult([], NOISE_META));
    envelope.result = null;
    expect(buildChartData(envelope, "avg_salary")).toEqual([]);
  });

  it("returns [] when rows is empty", () => {
    const result = makeResult([], NOISE_META);
    expect(buildChartData(makeEnvelope(result), "avg_salary")).toEqual([]);
  });

  it("throws when column has no noise metadata", () => {
    const result = makeResult(
      [makeRow({ dept: "X" }, { count: 100 })],
      NOISE_META
    );
    expect(() => buildChartData(makeEnvelope(result), "nonexistent")).toThrow(
      "nonexistent"
    );
  });
});

// ─── pickDefaultColumn ────────────────────────────────────────────────────────

describe("pickDefaultColumn", () => {
  it("returns first column in noise metadata", () => {
    const result = makeResult(
      [makeRow({ dept: "X" }, { avg_salary: 100 })],
      NOISE_META
    );
    expect(pickDefaultColumn(makeEnvelope(result))).toBe("avg_salary");
  });

  it("returns null when result is null", () => {
    const envelope = makeEnvelope(makeResult([], NOISE_META));
    envelope.result = null;
    expect(pickDefaultColumn(envelope)).toBeNull();
  });
});
