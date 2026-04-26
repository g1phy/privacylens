/**
 * Client-only types — not generated from the OpenAPI spec.
 * These represent in-progress query state that never leaves the browser.
 */

/**
 * A query being composed by the user before submission.
 * Converted to a QueryRequest (from shared/types) just before the API call.
 */
/**
 * Mechanism selector on the client.
 *
 * - "auto"     — backend chooses (current default; historic behaviour).
 * - "laplace"  — force Laplace; δ MUST be null.
 * - "gaussian" — force Gaussian (ε, δ)-DP; δ MUST be in (0, 1) — the backend
 *                currently enforces δ ≥ 1e-9 and will 422 if it's missing.
 *
 * "exponential" is NOT offered as a user-selectable mechanism today: on this
 * codepath (aggregation queries) it is selected by the pipeline for bounded
 * summations only, not by the analyst. Keeping the choice to the two mass
 * mechanisms keeps the UI honest — see frontend.md §12.1.
 */
export type DraftMechanism = "auto" | "laplace" | "gaussian";

export interface QueryDraft {
  /** Client-generated UUID used as a stable key until the server assigns query_id. */
  query_id_temp: string;
  dataset_id: string;
  sql: string;
  sensitivity_hints: Record<string, { min: number; max: number }>;
  epsilon: number;
  mechanism: DraftMechanism;
  /**
   * Gaussian (ε, δ)-DP failure probability. Only meaningful when
   * ``mechanism === "gaussian"``; undefined for Laplace / auto. The backend
   * rejects `mechanism=gaussian` with `delta=null`, and Laplace + a non-null
   * delta — so `buildQueryPayload` strips δ whenever the mechanism is not
   * Gaussian. Typical range: 1e-9 … 1e-5.
   */
  delta?: number;
  min_group_size: number;
  async: boolean;

  // ── Derived fields (recomputed whenever sql/epsilon/dataset_id change) ─────

  /** SHA256(dataset_id + normalised_sql + epsilon_bin). Used as TanStack Query key. */
  fingerprint: string;
  /** true when sql is non-empty and dataset_id is set. */
  isValid: boolean;
  /** Normalised WHERE-clause predicate tokens for client-side diff-attack detection. */
  predicateSet: Set<string>;
}

/**
 * A single WHERE clause filter built in the visual query builder.
 * Matches the FilterClause schema in shared/types but may exist here
 * before the user has finished constructing it (partial state).
 */
export interface FilterClause {
  column: string;
  op: "eq" | "neq" | "lt" | "lte" | "gt" | "gte" | "in" | "between";
  value?: string | number | null;
  values?: (string | number)[];
  min?: number;
  max?: number;
}
