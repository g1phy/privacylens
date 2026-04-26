/**
 * attackSurface — pure graph builder for the Attack Surface Map.
 *
 * Input: audit entries (as already fetched by QueryHistoryTable via the
 * ["audit"] query key — we share the cache, we don't re-fetch).
 * Output: a node/edge graph suitable for a radial SVG layout.
 *
 * Edges come from the backend detector's `related_query_ids` field on each
 * AttackFlag. If entry A carries a flag whose related_query_ids contain B,
 * we treat (A, B) as an edge and annotate it with the set of flags that
 * link them. Edges are undirected — we canonicalise endpoint order so a
 * pair is never drawn twice.
 *
 * All pure functions — no React, no SVG. The component in
 * `components/history/AttackSurfaceMap.tsx` consumes these types.
 */
import type { AuditEntry, AttackFlag, AttackSeverity } from "shared/types";

export interface SurfaceNode {
  queryId: string;
  datasetId: string;
  timestamp: string;
  epsilonSpent: number;
  /** Own attack flags (for node coloring). */
  flags: AttackFlag[];
  /** Highest severity among own flags, or null if none. */
  maxSeverity: AttackSeverity | null;
}

export interface SurfaceEdge {
  /** Canonical endpoint order (lexicographic query_id). */
  a: string;
  b: string;
  /** Flags that created this relationship (may be from either endpoint). */
  flags: AttackFlag[];
  /** Highest severity across linking flags — drives edge color. */
  maxSeverity: AttackSeverity;
  /** AttackTypes present, de-duplicated — for the explainer panel. */
  types: string[];
}

export interface SurfaceGraph {
  nodes: SurfaceNode[];
  edges: SurfaceEdge[];
  /** Distinct dataset ids, in encounter order. Drives the cluster hues. */
  datasets: string[];
}

const SEVERITY_RANK: Record<AttackSeverity, number> = {
  info: 0,
  warning: 1,
  critical: 2,
};

function maxSeverity(flags: AttackFlag[]): AttackSeverity | null {
  if (flags.length === 0) return null;
  return flags.reduce<AttackSeverity>((acc, f) => {
    return SEVERITY_RANK[f.severity] > SEVERITY_RANK[acc] ? f.severity : acc;
  }, flags[0].severity);
}

/** Stable canonical (a, b) order so (A, B) === (B, A). */
function canonEdgeKey(x: string, y: string): [string, string] {
  return x <= y ? [x, y] : [y, x];
}

/**
 * Build a surface graph from an unfiltered slice of audit entries.
 * Entries whose related_query_ids reference an id not in the input are
 * silently dropped — we don't synthesize ghost nodes.
 */
export function buildSurfaceGraph(entries: AuditEntry[]): SurfaceGraph {
  const nodes: SurfaceNode[] = entries.map((e) => ({
    queryId: e.query_id,
    datasetId: e.dataset_id,
    timestamp: e.timestamp,
    epsilonSpent: e.epsilon_spent,
    flags: e.attack_flags,
    maxSeverity: maxSeverity(e.attack_flags),
  }));

  const known = new Set(nodes.map((n) => n.queryId));
  const edgeMap = new Map<string, SurfaceEdge>();

  for (const entry of entries) {
    for (const flag of entry.attack_flags) {
      for (const other of flag.related_query_ids) {
        if (other === entry.query_id) continue;
        if (!known.has(other)) continue; // dangling reference — skip
        const [a, b] = canonEdgeKey(entry.query_id, other);
        const key = `${a}|${b}`;
        const existing = edgeMap.get(key);
        if (existing) {
          existing.flags.push(flag);
          if (!existing.types.includes(flag.type)) existing.types.push(flag.type);
          if (SEVERITY_RANK[flag.severity] > SEVERITY_RANK[existing.maxSeverity]) {
            existing.maxSeverity = flag.severity;
          }
        } else {
          edgeMap.set(key, {
            a,
            b,
            flags: [flag],
            maxSeverity: flag.severity,
            types: [flag.type],
          });
        }
      }
    }
  }

  const datasets: string[] = [];
  const seenDs = new Set<string>();
  for (const n of nodes) {
    if (!seenDs.has(n.datasetId)) {
      seenDs.add(n.datasetId);
      datasets.push(n.datasetId);
    }
  }

  return {
    nodes,
    edges: Array.from(edgeMap.values()),
    datasets,
  };
}

// ── Layout ───────────────────────────────────────────────────────────────────

export interface NodePosition {
  queryId: string;
  x: number;
  y: number;
  /** Radius in pixels — proportional to sqrt(epsilon_spent). */
  r: number;
}

export interface LayoutOptions {
  width: number;
  height: number;
  /** Padding from the container edge. */
  pad?: number;
  /** Min/max node radius in pixels. */
  rMin?: number;
  rMax?: number;
}

/**
 * Radial layout grouped by dataset: each dataset occupies a contiguous arc;
 * entries within a dataset are sorted by timestamp ascending. Node radius
 * scales sqrt-ly with epsilon_spent so a 10ε query doesn't dwarf a 0.1ε
 * one by 100x.
 */
export function layoutSurfaceGraph(
  graph: SurfaceGraph,
  opts: LayoutOptions
): Map<string, NodePosition> {
  const { width, height, pad = 32, rMin = 6, rMax = 22 } = opts;
  const cx = width / 2;
  const cy = height / 2;
  const ringR = Math.max(0, Math.min(width, height) / 2 - pad - rMax);

  // Group nodes by dataset preserving dataset encounter order.
  const byDs = new Map<string, SurfaceNode[]>();
  for (const n of graph.nodes) {
    const arr = byDs.get(n.datasetId) ?? [];
    arr.push(n);
    byDs.set(n.datasetId, arr);
  }
  for (const arr of byDs.values()) {
    arr.sort((a, b) => a.timestamp.localeCompare(b.timestamp));
  }

  // Ordered pass: iterate datasets in `graph.datasets` order.
  const ordered: SurfaceNode[] = [];
  for (const ds of graph.datasets) {
    for (const n of byDs.get(ds) ?? []) ordered.push(n);
  }

  const total = ordered.length;
  const maxEps = ordered.reduce((m, n) => Math.max(m, n.epsilonSpent), 0.01);

  const positions = new Map<string, NodePosition>();
  ordered.forEach((n, i) => {
    const angle = total > 0 ? (2 * Math.PI * i) / total - Math.PI / 2 : 0;
    const x = cx + ringR * Math.cos(angle);
    const y = cy + ringR * Math.sin(angle);
    const frac = Math.sqrt(Math.max(0, n.epsilonSpent) / maxEps);
    const r = rMin + (rMax - rMin) * frac;
    positions.set(n.queryId, { queryId: n.queryId, x, y, r });
  });
  return positions;
}

// ── Color helpers ────────────────────────────────────────────────────────────

/** Deterministic hue for a dataset id — same id → same color every time. */
export function datasetHue(datasetId: string): number {
  let hash = 0;
  for (let i = 0; i < datasetId.length; i++) {
    hash = (hash * 31 + datasetId.charCodeAt(i)) & 0xffffffff;
  }
  return Math.abs(hash) % 360;
}

export function severityColor(sev: AttackSeverity | null): string {
  switch (sev) {
    case "critical":
      return "#dc2626"; // red-600
    case "warning":
      return "#d97706"; // amber-600
    case "info":
      return "#2563eb"; // blue-600
    default:
      return "#9ca3af"; // gray-400
  }
}
