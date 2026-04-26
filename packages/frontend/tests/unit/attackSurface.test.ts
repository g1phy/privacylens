/**
 * Tests for lib/attackSurface.ts — pure graph + layout helpers behind the
 * Attack Surface Map. The React component composes these; edge dedup,
 * severity max, and layout geometry are covered here.
 */
import { describe, it, expect } from "vitest";
import {
  buildSurfaceGraph,
  datasetHue,
  layoutSurfaceGraph,
  severityColor,
} from "../../src/lib/attackSurface";
import type {
  AuditEntry,
  AttackFlag,
  AttackSeverity,
} from "../../../shared/types";

// ── Fixtures ─────────────────────────────────────────────────────────────────

function flag(
  type: AttackFlag["type"],
  severity: AttackSeverity,
  related: string[],
  description = "test"
): AttackFlag {
  return {
    type,
    severity,
    description,
    related_query_ids: related,
    mitigation_applied: "noise_injection",
  };
}

function entry(overrides: Partial<AuditEntry> = {}): AuditEntry {
  return {
    event_id: "evt-" + Math.random(),
    timestamp: "2026-04-24T10:00:00Z",
    event_type: "query_completed",
    query_id: "q-1",
    dataset_id: "employees_demo",
    epsilon_spent: 0.5,
    query_fingerprint: "fp-1",
    attack_flags: [],
    ...overrides,
  };
}

// ── buildSurfaceGraph ────────────────────────────────────────────────────────

describe("buildSurfaceGraph", () => {
  it("empty input yields empty graph", () => {
    const g = buildSurfaceGraph([]);
    expect(g.nodes).toHaveLength(0);
    expect(g.edges).toHaveLength(0);
    expect(g.datasets).toHaveLength(0);
  });

  it("one node per audit entry, no edges when no flags", () => {
    const g = buildSurfaceGraph([
      entry({ query_id: "a" }),
      entry({ query_id: "b", dataset_id: "other" }),
    ]);
    expect(g.nodes).toHaveLength(2);
    expect(g.edges).toHaveLength(0);
    expect(g.datasets).toEqual(["employees_demo", "other"]);
  });

  it("creates one edge per related_query_id, undirected-canonical", () => {
    const g = buildSurfaceGraph([
      entry({
        query_id: "a",
        attack_flags: [flag("differencing", "warning", ["b"])],
      }),
      entry({ query_id: "b" }),
    ]);
    expect(g.edges).toHaveLength(1);
    expect(g.edges[0].a).toBe("a");
    expect(g.edges[0].b).toBe("b");
  });

  it("deduplicates reciprocal edges (A→B and B→A are one)", () => {
    const g = buildSurfaceGraph([
      entry({
        query_id: "a",
        attack_flags: [flag("differencing", "warning", ["b"])],
      }),
      entry({
        query_id: "b",
        attack_flags: [flag("differencing", "warning", ["a"])],
      }),
    ]);
    expect(g.edges).toHaveLength(1);
    // Both flags merged onto the single edge
    expect(g.edges[0].flags).toHaveLength(2);
  });

  it("edge maxSeverity is the highest across contributing flags", () => {
    const g = buildSurfaceGraph([
      entry({
        query_id: "a",
        attack_flags: [
          flag("differencing", "info", ["b"]),
          flag("averaging", "critical", ["b"]),
        ],
      }),
      entry({ query_id: "b" }),
    ]);
    expect(g.edges[0].maxSeverity).toBe("critical");
    expect(g.edges[0].types).toEqual(
      expect.arrayContaining(["differencing", "averaging"])
    );
  });

  it("drops edges that reference unknown query ids", () => {
    const g = buildSurfaceGraph([
      entry({
        query_id: "a",
        attack_flags: [flag("differencing", "warning", ["z-missing"])],
      }),
    ]);
    expect(g.edges).toHaveLength(0);
  });

  it("node.maxSeverity reflects the entry's own worst flag", () => {
    const g = buildSurfaceGraph([
      entry({
        query_id: "a",
        attack_flags: [
          flag("differencing", "info", []),
          flag("averaging", "warning", []),
        ],
      }),
    ]);
    expect(g.nodes[0].maxSeverity).toBe("warning");
  });

  it("datasets list preserves encounter order, de-duplicated", () => {
    const g = buildSurfaceGraph([
      entry({ query_id: "a", dataset_id: "ds1" }),
      entry({ query_id: "b", dataset_id: "ds2" }),
      entry({ query_id: "c", dataset_id: "ds1" }),
    ]);
    expect(g.datasets).toEqual(["ds1", "ds2"]);
  });
});

// ── layoutSurfaceGraph ───────────────────────────────────────────────────────

describe("layoutSurfaceGraph", () => {
  it("assigns a position to every node", () => {
    const g = buildSurfaceGraph([
      entry({ query_id: "a" }),
      entry({ query_id: "b" }),
      entry({ query_id: "c" }),
    ]);
    const pos = layoutSurfaceGraph(g, { width: 400, height: 400 });
    expect(pos.size).toBe(3);
    for (const n of g.nodes) {
      expect(pos.has(n.queryId)).toBe(true);
    }
  });

  it("radius scales sqrt-ly with epsilon_spent", () => {
    const g = buildSurfaceGraph([
      entry({ query_id: "small", epsilon_spent: 0.1 }),
      entry({ query_id: "big", epsilon_spent: 10 }),
    ]);
    const pos = layoutSurfaceGraph(g, { width: 400, height: 400 });
    const rSmall = pos.get("small")!.r;
    const rBig = pos.get("big")!.r;
    expect(rBig).toBeGreaterThan(rSmall);
    expect(rBig).toBeLessThan(rSmall * 100); // sqrt, not linear
  });

  it("respects rMin / rMax bounds", () => {
    const g = buildSurfaceGraph([
      entry({ query_id: "a", epsilon_spent: 0 }),
      entry({ query_id: "b", epsilon_spent: 100 }),
    ]);
    const pos = layoutSurfaceGraph(g, {
      width: 400,
      height: 400,
      rMin: 5,
      rMax: 20,
    });
    expect(pos.get("a")!.r).toBeGreaterThanOrEqual(5);
    expect(pos.get("b")!.r).toBeLessThanOrEqual(20);
  });

  it("nodes are placed within the padded viewport", () => {
    const g = buildSurfaceGraph(
      Array.from({ length: 6 }, (_, i) =>
        entry({ query_id: `q${i}` })
      )
    );
    const pos = layoutSurfaceGraph(g, { width: 400, height: 400, pad: 20 });
    for (const p of pos.values()) {
      expect(p.x).toBeGreaterThan(0);
      expect(p.x).toBeLessThan(400);
      expect(p.y).toBeGreaterThan(0);
      expect(p.y).toBeLessThan(400);
    }
  });
});

// ── Color helpers ────────────────────────────────────────────────────────────

describe("datasetHue + severityColor", () => {
  it("same dataset id → same hue", () => {
    expect(datasetHue("employees_demo")).toBe(datasetHue("employees_demo"));
  });

  it("different dataset ids usually give different hues", () => {
    expect(datasetHue("a")).not.toBe(datasetHue("z"));
  });

  it("severity colors are distinct across severities", () => {
    const colors = new Set([
      severityColor("info"),
      severityColor("warning"),
      severityColor("critical"),
      severityColor(null),
    ]);
    expect(colors.size).toBe(4);
  });
});
