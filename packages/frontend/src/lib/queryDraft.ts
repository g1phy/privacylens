import type { DraftMechanism, QueryDraft } from "../types/query-draft";

/** Default Gaussian δ when the user flips mechanism to "gaussian" without
 * typing a value. 1e-6 is the standard textbook starting point for
 * (ε, δ)-DP — well below 1/N for any demo dataset. */
export const DEFAULT_GAUSSIAN_DELTA = 1e-6;

// ─── Epsilon bins ─────────────────────────────────────────────────────────────

// The backend snaps each request to the smallest bin >= requested ε
// (`_EPSILON_BINS` in app/core/dp_engine/pipeline.py), then debits a fixed
// `EPSILON_TEST = 0.5` for the noisy-suppression threshold. Anything that
// snaps to ≤ 0.5 leaves zero (or negative) budget for the actual aggregation
// and the API returns HTTP 400 ("Choose a bin above 0.5"). Bins 0.1 and 0.5
// were therefore dead — they let the user pick a value the backend was
// guaranteed to reject. Floor is now 1.0; if you ever lower EPSILON_TEST on
// the backend you can add 0.5 back here, but keep the two lists aligned.
export const EPSILON_BINS = [1.0, 2.0, 5.0, 10.0];

export function epsilonBin(requested: number): number {
  return EPSILON_BINS.find((b) => b >= requested) ?? EPSILON_BINS[EPSILON_BINS.length - 1];
}

export function showBinWarning(requested: number): boolean {
  return epsilonBin(requested) > requested;
}

// ─── Fingerprint ──────────────────────────────────────────────────────────────

/** Normalize SQL for dedup: collapse whitespace, lowercase. */
function normalizeSql(sql: string): string {
  return sql.replace(/\s+/g, " ").trim().toLowerCase();
}

/**
 * Stable fingerprint for TanStack Query key deduplication.
 * Identifies (dataset_id, normalized_sql, epsilon_bin, mechanism) uniquely.
 *
 * Mechanism is folded in so toggling Laplace ↔ Gaussian invalidates any
 * in-flight simulation cache: a Gaussian draft must never render against a
 * Laplace preview envelope.
 */
export function fingerprintDraft(
  datasetId: string,
  sql: string,
  epsilon: number,
  mechanism: DraftMechanism = "auto"
): string {
  const key = [
    datasetId,
    epsilonBin(epsilon).toFixed(1),
    mechanism,
    normalizeSql(sql),
  ].join("|");
  return btoa(encodeURIComponent(key)).replace(/=/g, "");
}

// ─── Predicate extraction ─────────────────────────────────────────────────────

/** Extract normalized WHERE predicate tokens from SQL for attack detection. */
function extractPredicates(sql: string): Set<string> {
  const normalized = normalizeSql(sql);
  const whereMatch = normalized.match(/where\s+(.+?)(?:\s+group\s+by|\s+order\s+by|\s+limit|$)/i);
  if (!whereMatch) return new Set();
  const predicates = whereMatch[1]
    .split(/\s+and\s+/i)
    .map((p) => p.trim())
    .filter(Boolean);
  return new Set(predicates);
}

// ─── Draft factory ────────────────────────────────────────────────────────────

let _draftCounter = 0;

export function createDraft(params: {
  datasetId: string;
  sql?: string;
  epsilon?: number;
  sensitivityHints?: Record<string, { min: number; max: number }>;
  minGroupSize?: number;
  mechanism?: DraftMechanism;
  delta?: number;
}): QueryDraft {
  const {
    datasetId,
    sql = "",
    epsilon = 1.0,
    sensitivityHints = {},
    minGroupSize = 5,
    mechanism = "auto",
    delta,
  } = params;

  _draftCounter += 1;
  const queryIdTemp = `draft-${Date.now()}-${_draftCounter}`;

  return {
    query_id_temp: queryIdTemp,
    dataset_id: datasetId,
    sql,
    sensitivity_hints: sensitivityHints,
    epsilon,
    mechanism,
    delta: mechanism === "gaussian" ? (delta ?? DEFAULT_GAUSSIAN_DELTA) : undefined,
    min_group_size: minGroupSize,
    async: false,
    fingerprint: fingerprintDraft(datasetId, sql, epsilon, mechanism),
    isValid: sql.trim().length > 0 && datasetId.length > 0,
    predicateSet: extractPredicates(sql),
  };
}

export function updateDraft(
  draft: QueryDraft,
  changes: Partial<
    Pick<
      QueryDraft,
      | "sql"
      | "epsilon"
      | "sensitivity_hints"
      | "min_group_size"
      | "dataset_id"
      | "mechanism"
      | "delta"
    >
  >
): QueryDraft {
  const sql = changes.sql ?? draft.sql;
  const epsilon = changes.epsilon ?? draft.epsilon;
  const datasetId = changes.dataset_id ?? draft.dataset_id;
  const mechanism = changes.mechanism ?? draft.mechanism;

  // δ handling rules:
  //   - Switch → Gaussian: use explicit delta if provided, else default to
  //     DEFAULT_GAUSSIAN_DELTA (never leave it undefined — backend 422s).
  //   - Switch → Laplace or auto: strip δ entirely; backend rejects non-null
  //     δ with Laplace.
  //   - Same mechanism: keep draft.delta unless explicitly overridden.
  let delta: number | undefined;
  if (mechanism === "gaussian") {
    delta = changes.delta ?? draft.delta ?? DEFAULT_GAUSSIAN_DELTA;
  } else {
    delta = undefined;
  }

  return {
    ...draft,
    ...changes,
    mechanism,
    delta,
    fingerprint: fingerprintDraft(datasetId, sql, epsilon, mechanism),
    isValid: sql.trim().length > 0 && datasetId.length > 0,
    predicateSet: extractPredicates(sql),
  };
}

// ─── API payload builder ──────────────────────────────────────────────────────

export interface QueryRequestPayload {
  dataset_id: string;
  query: {
    type: "aggregation";
    sql: string;
    sensitivity_hints: Record<string, { min: number; max: number }>;
  };
  privacy: {
    epsilon: number;
    mechanism: DraftMechanism;
    /** Only emitted for Gaussian. Omitted entirely for Laplace / auto —
     * the backend's PrivacyOptions rejects non-null δ with Laplace. */
    delta?: number;
  };
  options: {
    async: boolean;
    min_group_size: number;
  };
}

export function buildQueryPayload(draft: QueryDraft): QueryRequestPayload {
  const privacy: QueryRequestPayload["privacy"] = {
    epsilon: draft.epsilon,
    mechanism: draft.mechanism,
  };
  if (draft.mechanism === "gaussian" && draft.delta != null) {
    privacy.delta = draft.delta;
  }

  return {
    dataset_id: draft.dataset_id,
    query: {
      type: "aggregation",
      sql: draft.sql,
      sensitivity_hints: draft.sensitivity_hints,
    },
    privacy,
    options: {
      async: draft.async,
      min_group_size: draft.min_group_size,
    },
  };
}

// ─── SQL builder for visual mode ──────────────────────────────────────────────

export type AggType = "COUNT" | "AVG" | "SUM" | "HISTOGRAM";

export function buildSQL(
  agg: AggType,
  aggColumn: string,
  groupBy: string[],
  tableName: string
): string {
  if (agg === "HISTOGRAM") {
    // Histogram = COUNT(*) grouped by the target column (+ any extra groupBy dims)
    const dims = [aggColumn, ...groupBy.filter((c) => c !== aggColumn)];
    return `SELECT ${dims.join(", ")}, COUNT(*) FROM ${tableName} GROUP BY ${dims.join(", ")}`;
  }
  const aggExpr = agg === "COUNT" ? "COUNT(*)" : `${agg}(${aggColumn})`;
  const selectParts = [...groupBy, aggExpr];
  const select = selectParts.join(", ");
  const groupByClause = groupBy.length > 0 ? ` GROUP BY ${groupBy.join(", ")}` : "";
  return `SELECT ${select} FROM ${tableName}${groupByClause}`;
}
