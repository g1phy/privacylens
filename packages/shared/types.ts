/**
 * GENERATED — do not edit manually.
 * Run `make generate-types` to regenerate from packages/backend/openapi.yaml.
 *
 * Source of truth: packages/backend/app/models/schemas.py
 *   → packages/backend/openapi.yaml
 *   → packages/shared/types.ts  (this file)
 *   → packages/frontend/src/**
 */

// ─── Primitive aliases ────────────────────────────────────────────────────────

export type QueryStatus = "pending" | "running" | "completed" | "failed" | "rejected";
export type SuppressionReason = "low_count" | "policy" | "budget";
export type NoiseLevel = "low" | "medium" | "high" | "dominated";
export type MechanismType = "laplace" | "gaussian" | "exponential";
export type CompositionMethod = "sequential";
export type AttackType =
  | "differencing"
  | "averaging"
  | "probing"
  | "cross_user_correlation";
export type AttackSeverity = "info" | "warning" | "critical";
/** Phase 3g — why the detector raised this flag. */
export type AttackReasonCode =
  | "exact_match"
  | "adjacent_range"
  | "partial_overlap"
  | "no_where_after_where"
  | "cross_user_similarity";
export type AllowedAggregation =
  | "count"
  | "sum"
  | "mean"
  | "histogram"
  | "median"
  | "quantile";
/** Phase 3e: "additive" = Laplace/Gaussian CI bounds are symmetric around
 * the noised value. "range_bounded" = exponential mechanism; the output
 * is guaranteed to lie in the column's configured [L, U] and all three
 * ci_half_width_* are set to (U-L)/2 as the honest worst-case. */
export type UncertaintyType = "additive" | "range_bounded";

// ─── Budget ───────────────────────────────────────────────────────────────────

export interface BudgetScopeDetail {
  total: number;
  consumed: number;
  remaining: number;
  reserved: number;
}

export interface DatasetBudget extends BudgetScopeDetail {
  dataset_id: string;
}

export interface BudgetSnapshot {
  /** NOTE: JSON key is "global" — Python alias for the reserved keyword */
  global: BudgetScopeDetail;
  datasets: DatasetBudget[];
  budget_exhausted: boolean;
}

// ─── Privacy Accounting ───────────────────────────────────────────────────────

export interface PrivacyAccounting {
  requested_epsilon: number;
  /** Cache bin used. Always ≥ requested_epsilon. */
  effective_epsilon: number;
  /** Actual charge to the ledger. Always ≤ effective_epsilon. */
  epsilon_spent: number;
  delta_spent: number;
  mechanism_used: MechanismType;
  composition_method: CompositionMethod;
  from_cache: boolean;
  /**
   * Phase 3-stab C5. Fixed ε reserved for the suppression / min-group
   * threshold test. 0 for simulated and cache-hit envelopes; matches
   * the backend's EPSILON_TEST constant otherwise. Optional so
   * responses produced before the stabilization pass still parse.
   */
  epsilon_test_spent?: number;
  /**
   * Phase 3-stab C5. ε that actually pays for the noisy aggregation —
   * i.e. the complement of epsilon_test_spent under epsilon_spent.
   * 0 for simulated and cache-hit envelopes. Optional for backward
   * compatibility.
   */
  epsilon_query_spent?: number;
}

// ─── Noise Metadata ───────────────────────────────────────────────────────────

/**
 * Per-column noise metadata. Stores HALF-WIDTHS — not absolute bounds.
 * Per-row CI bounds are computed at render time only:
 *   [estimate - ci_half_width_95, estimate + ci_half_width_95]
 * See noiseUtils.ts for the only place absolute bounds are created.
 */
export interface ColumnNoiseMetadata {
  noise_scale: number;
  sensitivity: number;
  mechanism: MechanismType;
  /** Half-width for 68% CI. Multiplier: −ln(0.32) ≈ 1.139 × noise_scale
   * (Laplace) or 1.0 × σ (Gaussian). For exponential this is (U-L)/2 —
   * see uncertainty_type. */
  ci_half_width_68: number;
  /** Half-width for 95% CI. Multiplier: −ln(0.05) ≈ 2.996 × noise_scale
   * (Laplace) or 1.96 × σ (Gaussian). For exponential: (U-L)/2. */
  ci_half_width_95: number;
  /** Half-width for 99% CI. Multiplier: −ln(0.01) ≈ 4.605 × noise_scale
   * (Laplace) or 2.576 × σ (Gaussian). For exponential: (U-L)/2. */
  ci_half_width_99: number;
  signal_to_noise_ratio: number;
  noise_dominates: boolean;
  /** Phase 3e: "additive" for Laplace/Gaussian (CIs are probabilistic
   * bounds around the noised value); "range_bounded" for exponential
   * (all three ci_half_width_* equal (U-L)/2, the deterministic
   * worst-case bound). Undefined is treated as "additive". */
  uncertainty_type?: UncertaintyType;
}

export interface NoiseMetadata {
  mechanism: MechanismType;
  composition_method: CompositionMethod;
  columns: Record<string, ColumnNoiseMetadata>;
}

// ─── Result ───────────────────────────────────────────────────────────────────

export interface ResultRow {
  group_key: Record<string, string | number>;
  /** null when suppressed === true */
  values: Record<string, number | null>;
  suppressed: boolean;
  suppression_reason: SuppressionReason | null;
  noise_level: NoiseLevel;
}

export interface QueryResult {
  rows: ResultRow[];
  total_rows: number;
  suppressed_row_count: number;
  noise_metadata: NoiseMetadata;
}

// ─── Attack ───────────────────────────────────────────────────────────────────

export interface AttackFlag {
  type: AttackType;
  severity: AttackSeverity;
  description: string;
  related_query_ids: string[];
  mitigation_applied: string;
  /** Phase 3g — canonical WHERE predicate that was clustered, if any. */
  normalized_predicate?: string | null;
  /** Phase 3g — Jaccard-style score in [0, 1] for the triggering comparison. */
  similarity_score?: number | null;
  /** Phase 3g — size of the detected semantic cluster (including this query). */
  cluster_size?: number | null;
  /** Phase 3g — true for cross_user_correlation flags. */
  cross_user?: boolean;
  /** Phase 3g — other users involved in a cross_user_correlation cluster. */
  related_user_ids?: string[];
  /** Phase 3g — machine-readable reason tag. */
  reason_code?: AttackReasonCode | null;
}

// ─── Query Metadata ───────────────────────────────────────────────────────────

export interface QueryMetadata {
  execution_time_ms: number;
  rows_scanned: number;
  sensitivity_computed: Record<string, number>;
  query_rewritten: boolean;
  outlier_records_excluded: number;
}

// ─── Simulation Extension ─────────────────────────────────────────────────────

export interface SimulationRecommendation {
  suggested_epsilon: number;
  reason: string;
  estimated_relative_error_at_suggested: number;
}

export interface SimulationExtension {
  simulation_id: string;
  epsilon_cost_preview: number;
  budget_remaining_after_preview: number;
  from_simulation_cache: boolean;
  recommendation: SimulationRecommendation | null;
}

// ─── Universal Result Envelope ────────────────────────────────────────────────

/**
 * Every query path returns this exact shape:
 *   POST /v1/queries, POST /v1/queries/simulate,
 *   GET  /v1/queries/{id}, WebSocket query_completed event.
 */
export interface QueryResultEnvelope {
  query_id: string;
  status: QueryStatus;
  simulated: boolean;
  cached: boolean;
  cache_expires_at: string | null;
  result: QueryResult | null;
  privacy_accounting: PrivacyAccounting;
  budget: BudgetSnapshot;
  attack_flags: AttackFlag[];
  query_metadata: QueryMetadata;
  simulation: SimulationExtension | null;
}

// ─── Error ────────────────────────────────────────────────────────────────────

export interface ErrorResponse {
  error: string;
  message: string;
  details: Record<string, unknown>;
  request_id: string;
}

// ─── Datasets ─────────────────────────────────────────────────────────────────

export interface DatasetSummary {
  dataset_id: string;
  display_name: string;
  description: string;
  row_count_approx: number;
  allowed_aggregations: AllowedAggregation[];
  epsilon_budget_total: number;
  min_group_size: number;
}

export interface DatasetsResponse {
  datasets: DatasetSummary[];
}

export interface ColumnDefinition {
  name: string;
  type: string;
  configured_min: number | null;
  configured_max: number | null;
  default_sensitivity: number | null;
  forbidden: boolean;
  description: string;
  categories?: string[];
}

export interface DatasetSchemaResponse {
  dataset_id: string;
  /** DuckDB view name — must be used as the FROM target in SQL. */
  table_name: string;
  columns: ColumnDefinition[];
  allowed_aggregations: AllowedAggregation[];
  min_group_size: number;
}

// ─── Cohort Preview ───────────────────────────────────────────────────────────

export interface FilterClause {
  column: string;
  op: "eq" | "neq" | "lt" | "lte" | "gt" | "gte" | "in" | "between";
  value?: string | number | null;
  values?: (string | number)[];
  min?: number;
  max?: number;
}

export interface CohortGroupResult {
  group_key: Record<string, string | number>;
  approximate_count: number;
  at_risk_of_suppression: boolean;
}

export interface CohortPreviewResponse {
  approximate_total_rows: number;
  groups: CohortGroupResult[];
  epsilon_spent: number;
  budget_after: BudgetSnapshot;
}

// ─── Audit ────────────────────────────────────────────────────────────────────

export interface AuditEntry {
  event_id: string;
  timestamp: string;
  event_type: string;
  query_id: string;
  dataset_id: string;
  epsilon_spent: number;
  query_fingerprint: string;
  attack_flags: AttackFlag[];
}

export interface AuditResponse {
  entries: AuditEntry[];
  total: number;
  next_cursor: string | null;
}

// ─── Budget Endpoint ──────────────────────────────────────────────────────────

export interface BudgetResponse {
  user_id: string;
  tenant_id: string;
  budget: BudgetSnapshot;
  composition_method: CompositionMethod;
  total_query_count: number;
}

// ─── WebSocket Events ─────────────────────────────────────────────────────────

export interface BudgetUpdateEvent {
  type: "budget_update";
  timestamp: string;
  trigger:
    | "query_completed"
    | "query_rolled_back"
    | "preview_completed"
    | "admin_adjustment";
  query_id: string | null;
  epsilon_delta: number;
  budget: BudgetSnapshot;
}

export interface BudgetWarningEvent {
  type: "budget_warning";
  timestamp: string;
  threshold_pct: number;
  remaining_epsilon: number;
  scope: "global" | "dataset";
  dataset_id: string | null;
}

export interface BudgetExhaustedEvent {
  type: "budget_exhausted";
  timestamp: string;
  scope: "global" | "dataset";
  dataset_id: string | null;
}

export interface QueryProgressEvent {
  type: "query_progress";
  query_id: string;
  timestamp: string;
  progress_pct: number;
  phase: "queued" | "running" | "noise_injection" | "post_processing";
  estimated_completion_at: string | null;
}

export interface QueryCompletedEvent {
  type: "query_completed";
  query_id: string;
  timestamp: string;
  result: QueryResultEnvelope;
}

export interface QueryFailedEvent {
  type: "query_failed";
  query_id: string;
  timestamp: string;
  error: ErrorResponse;
  epsilon_rolled_back: number;
}

export interface QueryRejectedEvent {
  type: "query_rejected";
  query_id: string;
  timestamp: string;
  reason: string;
  error: ErrorResponse;
  epsilon_rolled_back: number;
}

export interface AttackFlagRaisedEvent {
  type: "attack_flag_raised";
  timestamp: string;
  query_id: string;
  flag: AttackFlag;
}

export type WsServerEvent =
  | BudgetUpdateEvent
  | BudgetWarningEvent
  | BudgetExhaustedEvent
  | QueryProgressEvent
  | QueryCompletedEvent
  | QueryFailedEvent
  | QueryRejectedEvent
  | AttackFlagRaisedEvent;
