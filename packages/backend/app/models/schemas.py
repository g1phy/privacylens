"""
Pydantic request/response models — source of truth for openapi.yaml.

Rules:
- Every field name must match the JSON key exactly (use alias for Python keywords).
- Never define types here that are already in shared/types.ts; this file generates them.
- Keep each section under ~50 lines.
"""
from __future__ import annotations

from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field
from pydantic import ConfigDict

# ─── Primitive aliases ────────────────────────────────────────────────────────

QueryStatus = Literal["pending", "running", "completed", "failed", "rejected"]
SuppressionReason = Literal["low_count", "policy", "budget"]
NoiseLevel = Literal["low", "medium", "high", "dominated"]
MechanismType = Literal["laplace", "gaussian", "exponential"]
CompositionMethod = Literal["sequential"]
AttackType = Literal[
    "differencing",
    "averaging",
    "probing",
    "cross_user_correlation",
]
AttackSeverity = Literal["info", "warning", "critical"]
AllowedAggregation = Literal[
    "count", "sum", "mean", "histogram", "median", "quantile"
]
UncertaintyType = Literal["additive", "range_bounded"]

# ─── Budget ───────────────────────────────────────────────────────────────────


class BudgetScopeDetail(BaseModel):
    total: float
    consumed: float
    remaining: float
    reserved: float


class DatasetBudget(BudgetScopeDetail):
    dataset_id: str


class BudgetSnapshot(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    global_budget: BudgetScopeDetail = Field(..., alias="global")
    datasets: list[DatasetBudget]
    budget_exhausted: bool


# ─── Privacy Accounting ───────────────────────────────────────────────────────


class PrivacyAccounting(BaseModel):
    requested_epsilon: float
    effective_epsilon: float
    epsilon_spent: float
    delta_spent: float
    mechanism_used: MechanismType
    composition_method: CompositionMethod
    from_cache: bool
    # Phase 3-stab C5: surface the fixed EPSILON_TEST component charged for
    # suppression / min-group testing, and the remainder that actually
    # pays for the noisy aggregation. Their sum equals `epsilon_spent`
    # for non-cached, non-simulated executions.
    # Defaults keep historical audit rows and pre-stabilization envelopes
    # deserializing unchanged.
    epsilon_test_spent: float = 0.0
    epsilon_query_spent: float = 0.0


# ─── Noise Metadata ───────────────────────────────────────────────────────────


class ColumnNoiseMetadata(BaseModel):
    noise_scale: float
    sensitivity: float
    mechanism: MechanismType
    ci_half_width_68: float
    ci_half_width_95: float
    ci_half_width_99: float
    signal_to_noise_ratio: float
    noise_dominates: bool
    # Phase 3e: flags whether the ci_half_width_* fields are additive
    # (Laplace / Gaussian: symmetric confidence intervals around the
    # noised value) or a non-probabilistic range bound (exponential
    # mechanism: output guaranteed to lie in [L, U], so all three CIs are
    # set to (U-L)/2 as the honest worst-case). Defaults to "additive"
    # so existing Laplace / Gaussian responses are unchanged.
    uncertainty_type: Optional[UncertaintyType] = "additive"


class NoiseMetadata(BaseModel):
    mechanism: MechanismType
    composition_method: CompositionMethod
    columns: dict[str, ColumnNoiseMetadata]


# ─── Result rows ─────────────────────────────────────────────────────────────


class ResultRow(BaseModel):
    group_key: dict[str, Union[str, int, float]]
    values: dict[str, Optional[float]]
    suppressed: bool
    suppression_reason: Optional[SuppressionReason]
    noise_level: NoiseLevel


class QueryResult(BaseModel):
    rows: list[ResultRow]
    total_rows: int
    suppressed_row_count: int
    noise_metadata: NoiseMetadata


# ─── Attack detection ─────────────────────────────────────────────────────────


class AttackFlag(BaseModel):
    """Structured result of a single attack-detector check (Phase 3g).

    ``type`` / ``severity`` / ``description`` / ``related_query_ids`` /
    ``mitigation_applied`` are the original Phase 3b fields and remain
    required so existing audit rows deserialize unchanged.

    Phase 3g adds optional, richer metadata. All added fields are
    ``Optional`` with a default so flag-producing code written before
    3g keeps working and historical audit rows (which lacked these
    fields) validate against the new schema.
    """

    type: AttackType
    severity: AttackSeverity
    description: str
    related_query_ids: list[str]
    mitigation_applied: str
    # ── Phase 3g additions ───────────────────────────────────────────────
    # Canonical per-predicate representation used for clustering. Used by
    # operators to confirm "yes, this is the probing cluster I saw" from
    # the audit log alone.
    normalized_predicate: Optional[str] = None
    # Final similarity score in [0, 1] against the matched historical
    # predicate. 1.0 = structural equality. Lower = partial / adjacent
    # overlap.
    similarity_score: Optional[float] = None
    # Number of historical queries in the cluster that triggered this
    # flag. 1 = pairwise match, >1 = repeated slice-and-compare.
    cluster_size: Optional[int] = None
    # True when the matched history includes at least one query from a
    # different user on the same dataset. Populated only for
    # ``cross_user_correlation`` flags (and also reported as a signal
    # on averaging/probing flags where applicable).
    cross_user: Optional[bool] = None
    # User IDs observed in the matched cluster, other than the current
    # caller. Masked by the caller if desired; we keep raw IDs here for
    # audit log usefulness.
    related_user_ids: Optional[list[str]] = None
    # Short machine-readable reason code. Useful for filtering audit
    # rows. Values: "exact_match", "adjacent_range", "partial_overlap",
    # "no_where_after_where", "cross_user_similarity".
    reason_code: Optional[str] = None


# ─── Query metadata ───────────────────────────────────────────────────────────


class QueryMetadata(BaseModel):
    execution_time_ms: int
    rows_scanned: int
    sensitivity_computed: dict[str, float]
    query_rewritten: bool
    outlier_records_excluded: int


# ─── Simulation extension ─────────────────────────────────────────────────────


class SimulationRecommendation(BaseModel):
    suggested_epsilon: float
    reason: str
    estimated_relative_error_at_suggested: float


class SimulationExtension(BaseModel):
    simulation_id: str
    epsilon_cost_preview: float
    budget_remaining_after_preview: float
    from_simulation_cache: bool
    recommendation: Optional[SimulationRecommendation]


# ─── Universal result envelope ────────────────────────────────────────────────


class QueryResultEnvelope(BaseModel):
    query_id: str
    status: QueryStatus
    simulated: bool
    cached: bool
    cache_expires_at: Optional[str]
    result: Optional[QueryResult]
    privacy_accounting: PrivacyAccounting
    budget: BudgetSnapshot
    attack_flags: list[AttackFlag]
    query_metadata: QueryMetadata
    simulation: Optional[SimulationExtension]


# ─── Error response ───────────────────────────────────────────────────────────


class ErrorResponse(BaseModel):
    error: str
    message: str
    details: dict[str, Any]
    request_id: str


# ─── Dataset endpoints ────────────────────────────────────────────────────────


class DatasetSummary(BaseModel):
    dataset_id: str
    display_name: str
    description: str
    row_count_approx: int
    allowed_aggregations: list[AllowedAggregation]
    epsilon_budget_total: float
    min_group_size: int


class DatasetsResponse(BaseModel):
    datasets: list[DatasetSummary]


class ColumnDefinition(BaseModel):
    name: str
    type: str
    configured_min: Optional[float] = None
    configured_max: Optional[float] = None
    default_sensitivity: Optional[float] = None
    forbidden: bool = False
    description: str = ""
    categories: Optional[list[str]] = None


class DatasetSchemaResponse(BaseModel):
    dataset_id: str
    table_name: str
    columns: list[ColumnDefinition]
    allowed_aggregations: list[AllowedAggregation]
    min_group_size: int


# ─── Query request ────────────────────────────────────────────────────────────


class SensitivityHint(BaseModel):
    min: float
    max: float


class QueryBody(BaseModel):
    type: Literal["aggregation"] = "aggregation"
    sql: str
    sensitivity_hints: dict[str, SensitivityHint] = Field(default_factory=dict)


class PrivacyOptions(BaseModel):
    epsilon: float
    mechanism: Literal["auto", "laplace", "gaussian"] = "auto"
    delta: Optional[float] = None


class QueryOptions(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    async_query: bool = Field(False, alias="async")
    min_group_size: int = 5


class QueryRequest(BaseModel):
    dataset_id: str
    query: QueryBody
    privacy: PrivacyOptions
    options: QueryOptions = Field(default_factory=QueryOptions)


# ─── Budget endpoint ──────────────────────────────────────────────────────────


class BudgetResponse(BaseModel):
    user_id: str
    tenant_id: str
    budget: BudgetSnapshot
    composition_method: CompositionMethod
    total_query_count: int


# ─── Cohort preview ───────────────────────────────────────────────────────────


class FilterClause(BaseModel):
    column: str
    op: Literal["eq", "neq", "lt", "lte", "gt", "gte", "in", "between"]
    value: Optional[Union[str, int, float]] = None
    values: Optional[list[Union[str, int, float]]] = None
    min: Optional[float] = None
    max: Optional[float] = None


class CohortPreviewRequest(BaseModel):
    dataset_id: str
    filters: list[FilterClause]
    group_by: list[str] = Field(default_factory=list)


class CohortGroupResult(BaseModel):
    group_key: dict[str, Union[str, int, float]]
    approximate_count: int
    at_risk_of_suppression: bool


class CohortPreviewResponse(BaseModel):
    approximate_total_rows: int
    groups: list[CohortGroupResult]
    epsilon_spent: float
    budget_after: BudgetSnapshot


# ─── Audit log ───────────────────────────────────────────────────────────────


class AuditEntry(BaseModel):
    event_id: str
    timestamp: str
    event_type: str
    query_id: str
    dataset_id: str
    epsilon_spent: float
    query_fingerprint: str
    attack_flags: list[AttackFlag]


class AuditResponse(BaseModel):
    entries: list[AuditEntry]
    total: int
    next_cursor: Optional[str]


# ─── Health ───────────────────────────────────────────────────────────────────


class HealthResponse(BaseModel):
    status: str


# ─── WebSocket events (included in OpenAPI for type generation) ───────────────


class BudgetUpdateEvent(BaseModel):
    type: Literal["budget_update"]
    timestamp: str
    trigger: Literal[
        "query_completed", "query_rolled_back", "preview_completed", "admin_adjustment"
    ]
    query_id: Optional[str]
    epsilon_delta: float
    budget: BudgetSnapshot


class BudgetWarningEvent(BaseModel):
    type: Literal["budget_warning"]
    timestamp: str
    threshold_pct: float
    remaining_epsilon: float
    scope: Literal["global", "dataset"]
    dataset_id: Optional[str]


class BudgetExhaustedEvent(BaseModel):
    type: Literal["budget_exhausted"]
    timestamp: str
    scope: Literal["global", "dataset"]
    dataset_id: Optional[str]


class QueryProgressEvent(BaseModel):
    type: Literal["query_progress"]
    query_id: str
    timestamp: str
    progress_pct: float
    phase: Literal["queued", "running", "noise_injection", "post_processing"]
    estimated_completion_at: Optional[str]


class QueryCompletedEvent(BaseModel):
    type: Literal["query_completed"]
    query_id: str
    timestamp: str
    result: QueryResultEnvelope


class QueryFailedEvent(BaseModel):
    type: Literal["query_failed"]
    query_id: str
    timestamp: str
    error: ErrorResponse
    epsilon_rolled_back: float


class QueryRejectedEvent(BaseModel):
    type: Literal["query_rejected"]
    query_id: str
    timestamp: str
    reason: str
    error: ErrorResponse
    epsilon_rolled_back: float


class AttackFlagRaisedEvent(BaseModel):
    type: Literal["attack_flag_raised"]
    timestamp: str
    query_id: str
    flag: AttackFlag


# Union used in WebSocket endpoint response model to force all event types
# into the generated OpenAPI schema components section.
WsEventUnion = Union[
    BudgetUpdateEvent,
    BudgetWarningEvent,
    BudgetExhaustedEvent,
    QueryProgressEvent,
    QueryCompletedEvent,
    QueryFailedEvent,
    QueryRejectedEvent,
    AttackFlagRaisedEvent,
]
