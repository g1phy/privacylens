"""
DP query pipeline — Part 3 implementation.

Flow:
  1. Validate QueryRequest against DatasetConfig
  2. Parse and rewrite SQL (clamp injection)
  3. Execute against DuckDB
  4. Per group: suppression check + Laplace noise
  5. Build QueryResultEnvelope

Budget is a placeholder in Part 3 (always approves; wired in Part 4).
"""
from __future__ import annotations

import math
import time
import uuid
from typing import Optional

import numpy as np

from app.config import settings
from app.core.budget.ledger import (
    BudgetExhaustedError,
    commit,
    get_snapshot,
    reserve,
    rollback,
)
from app.core.budget import authoritative, shadow_accountant
from app.core.budget.authoritative import AuthoritativeAccountantError
from app.core import metrics as app_metrics
from app.core import request_context
from app.core.dataset_registry import DATASETS, ColumnConfig, DatasetConfig
from app.core.governance import (
    PolicyViolationError,
    evaluate_query_policy,
)
from app.core.roles import ROLE_ANALYST
from app.core.dp_engine.mechanisms import (
    build_exponential_column_metadata,
    build_gaussian_column_metadata_with_sensitivity,
    build_laplace_column_metadata_with_sensitivity,
    exponential_quantile,
    gaussian_mechanism,
    laplace_mechanism,
)
from app.core.dp_engine.sensitivity import (
    avg_sensitivity,
    count_sensitivity,
    sum_sensitivity,
)
from app.core.dp_engine.suppression import should_suppress
from app.core.query.executor import run_sql
from app.core.query.parser import AggExpr, ParsedQuery, QueryParseError, parse_sql
from app.core.query.rewriter import QUANTILE_VALUES_SUFFIX, rewrite
from app.models.schemas import (
    BudgetScopeDetail,
    BudgetSnapshot,
    ColumnNoiseMetadata,
    DatasetBudget,
    NoiseMetadata,
    NoiseLevel,
    PrivacyAccounting,
    QueryMetadata,
    QueryRequest,
    QueryResult,
    QueryResultEnvelope,
    ResultRow,
)

# Re-export so API layer can catch it without importing ledger directly.
__all__ = [
    "AuthoritativeAccountantError",
    "BudgetExhaustedError",
    "PolicyViolationError",
    "QueryValidationError",
    "run_dp_query",
]

# ─── Epsilon cache bins ───────────────────────────────────────────────────────

_EPSILON_BINS: list[float] = [0.1, 0.5, 1.0, 2.0, 5.0, 10.0]

# Fixed ε reserved for the noisy suppression threshold. Debited from the
# query's effective epsilon so the total privacy cost charged to the budget
# (effective_eps) equals ε_test + ε_query.
EPSILON_TEST: float = 0.5


# ─── Test seam: deterministic per-query RNG (TEST-ONLY) ──────────────────────
#
# Production query execution constructs an unseeded NumPy Generator (see
# ``_make_query_rng`` below) so DP noise is unpredictable, as the privacy
# guarantee requires. A handful of integration tests need to assert
# deterministic *suppression* behaviour against a fixed fixture, which
# becomes flaky when the noisy-threshold draw straddles ``min_group_size``.
# Tests that need that determinism call :func:`set_test_rng_seed` (typically
# from a fixture that resets it on teardown).
#
# Safety: this hook is *module-private state*. There is no HTTP-reachable
# code path that mutates ``_TEST_RNG_SEED`` — neither the request body, the
# query SQL, nor any settings flag flows into it — so the production DP
# guarantee is untouched. The pytest autouse fixtures below (added in
# tests/conftest.py) defensively clear the seed between every test so it
# cannot leak across tests either.
_TEST_RNG_SEED: Optional[int] = None


def set_test_rng_seed(seed: Optional[int]) -> None:
    """TEST-ONLY: force the next query's RNG to a known seed.

    Pass ``None`` to clear. Calling this in production is a privacy bug —
    keep it pinned to test code (and the autouse reset fixture).
    """
    global _TEST_RNG_SEED
    _TEST_RNG_SEED = seed


def _make_query_rng() -> np.random.Generator:
    """Construct the per-query RNG.

    In production ``_TEST_RNG_SEED`` is ``None``, which makes
    ``np.random.default_rng(None)`` equivalent to ``np.random.default_rng()``
    — i.e. fresh entropy, as before. The seam exists so individual tests can
    pin the noise stream without mutating any production behaviour.
    """
    return np.random.default_rng(_TEST_RNG_SEED)


def _effective_epsilon(requested: float) -> float:
    """Snap to the smallest cache bin >= requested."""
    for b in _EPSILON_BINS:
        if b >= requested:
            return b
    return _EPSILON_BINS[-1]  # cap at 10.0


# ─── Validation ───────────────────────────────────────────────────────────────


class QueryValidationError(ValueError):
    pass


def _validate(parsed: ParsedQuery, cfg: DatasetConfig) -> None:
    """Raise QueryValidationError if the query is not legal for this dataset."""
    # Table name must match the registered view
    if parsed.table_name.lower() != cfg.table_name.lower():
        raise QueryValidationError(
            f"Table '{parsed.table_name}' is not the '{cfg.dataset_id}' view "
            f"(expected '{cfg.table_name}')"
        )

    col_map = {c.name: c for c in cfg.columns}
    allowed_aggs = set(cfg.allowed_aggregations)

    for agg in parsed.aggregations:
        # Map "avg" to "mean" for the registry check
        registry_func = "mean" if agg.func == "avg" else agg.func
        if registry_func not in allowed_aggs:
            raise QueryValidationError(
                f"Aggregation '{agg.func}' is not allowed for dataset "
                f"'{cfg.dataset_id}'. Allowed: {sorted(allowed_aggs)}"
            )
        if agg.column is not None:
            if agg.column not in col_map:
                raise QueryValidationError(
                    f"Column '{agg.column}' not found in dataset '{cfg.dataset_id}'"
                )
            cc = col_map[agg.column]
            if cc.forbidden:
                raise QueryValidationError(
                    f"Column '{agg.column}' is forbidden in dataset '{cfg.dataset_id}'"
                )

    for col in parsed.group_by_cols:
        if col not in col_map:
            raise QueryValidationError(
                f"GROUP BY column '{col}' not found in dataset '{cfg.dataset_id}'"
            )


# ─── Noise-level helper ───────────────────────────────────────────────────────


def _noise_level(snr: float) -> NoiseLevel:
    if snr >= 10.0:
        return "low"
    elif snr >= 3.0:
        return "medium"
    elif snr >= 1.0:
        return "high"
    return "dominated"


# ─── Budget snapshot builder ──────────────────────────────────────────────────


def _build_budget_snapshot(tenant_id: str, user_id: str) -> BudgetSnapshot:
    """Convert ledger snapshot dict into a BudgetSnapshot Pydantic model."""
    raw = get_snapshot(tenant_id, user_id)
    g = raw["global"]
    global_scope = BudgetScopeDetail(
        total=g["total"],
        consumed=g["consumed"],
        reserved=g["reserved"],
        remaining=g["remaining"],
    )
    datasets = [
        DatasetBudget(
            dataset_id=d["dataset_id"],
            total=d["total"],
            consumed=d["consumed"],
            reserved=d["reserved"],
            remaining=d["remaining"],
        )
        for d in raw["datasets"]
    ]
    return BudgetSnapshot(
        **{"global": global_scope},
        datasets=datasets,
        budget_exhausted=raw["budget_exhausted"],
    )


# ─── Per-row DP processing ───────────────────────────────────────────────────


def _process_row(
    raw: dict,
    parsed: ParsedQuery,
    cfg: DatasetConfig,
    epsilon_query: float,
    epsilon_test: float,
    min_group_size: int,
    rng: np.random.Generator,
    mechanism: str = "laplace",
    delta: float = 0.0,
) -> tuple[ResultRow, dict[str, float]]:
    """Apply DP to one DuckDB result row.

    Returns (ResultRow, sensitivity_map).

    The suppression threshold is ALWAYS Laplace regardless of the
    per-aggregation mechanism — it uses a fixed ε_test and a binary
    outcome, which is what the Laplace-based noisy-count test is
    designed for. Only numeric aggregations route through the selected
    mechanism.
    """
    col_map = {c.name: c for c in cfg.columns}

    true_count = int(raw["_group_size"])
    group_key = {k: raw[k] for k in parsed.group_by_cols if k in raw}
    agg_aliases = {agg.alias for agg in parsed.aggregations}

    # Suppression check — debits epsilon_test from the query's allocation.
    suppressed = should_suppress(true_count, min_group_size, rng, epsilon_test)
    if suppressed:
        return (
            ResultRow(
                group_key=group_key,
                values={alias: None for alias in agg_aliases},
                suppressed=True,
                suppression_reason="low_count",
                noise_level="dominated",
            ),
            {},
        )

    # Noise injection per aggregation
    values: dict[str, Optional[float]] = {}
    noise_meta: dict[str, ColumnNoiseMetadata] = {}
    sensitivity_map: dict[str, float] = {}
    snrs: list[float] = []

    for agg in parsed.aggregations:
        true_val = float(raw[agg.alias]) if raw[agg.alias] is not None else 0.0

        if agg.func == "count":
            sens = count_sensitivity()
        elif agg.func == "sum":
            cc = col_map[agg.column]  # type: ignore[index]
            sens = sum_sensitivity(cc)
        elif agg.func == "avg":
            cc = col_map[agg.column]  # type: ignore[index]
            sens = avg_sensitivity(cc, true_count)
        else:
            sens = 1.0

        if mechanism == "gaussian":
            noisy_val, noise_scale = gaussian_mechanism(
                true_val, sens, epsilon_query, delta, rng
            )
        else:
            noisy_val, noise_scale = laplace_mechanism(
                true_val, sens, epsilon_query, rng
            )

        # COUNT and AVG can't be negative
        if agg.func in ("count",):
            noisy_val = max(0.0, noisy_val)

        values[agg.alias] = noisy_val
        sensitivity_map[agg.alias] = sens
        if mechanism == "gaussian":
            col_meta = build_gaussian_column_metadata_with_sensitivity(
                noise_scale=noise_scale,
                sensitivity=sens,
                true_value=true_val,
            )
        else:
            col_meta = build_laplace_column_metadata_with_sensitivity(
                noise_scale=noise_scale,
                sensitivity=sens,
                true_value=true_val,
            )
        noise_meta[agg.alias] = col_meta
        snrs.append(col_meta.signal_to_noise_ratio)

    min_snr = min(snrs) if snrs else 0.0
    row_noise_level = _noise_level(min_snr)

    result_row = ResultRow(
        group_key=group_key,
        values=values,
        suppressed=False,
        suppression_reason=None,
        noise_level=row_noise_level,
    )
    return result_row, sensitivity_map


# ─── Per-row DP processing — quantile / median (Phase 3e) ────────────────────


def _process_quantile_row(
    raw: dict,
    parsed: ParsedQuery,
    cfg: DatasetConfig,
    epsilon_query: float,
    epsilon_test: float,
    min_group_size: int,
    rng: np.random.Generator,
) -> tuple[ResultRow, dict[str, float]]:
    """Apply the exponential mechanism to one DuckDB quantile result row.

    The rewritten SQL for a quantile query returns exactly one row with
    the shape ``{_group_size: int, <alias>__values: list[float]}``.
    Suppression runs identically to the scalar path (Laplace-based
    noisy-count test against ``min_group_size``). If the sample passes
    suppression, we hand the list to ``exponential_quantile`` and build
    a scalar ResultRow with the estimate.
    """
    assert len(parsed.aggregations) == 1
    agg = parsed.aggregations[0]
    col_map = {c.name: c for c in cfg.columns}
    assert agg.column is not None and agg.column in col_map
    cc = col_map[agg.column]
    assert cc.configured_min is not None and cc.configured_max is not None
    assert agg.q is not None

    true_count = int(raw["_group_size"])

    suppressed = should_suppress(true_count, min_group_size, rng, epsilon_test)
    if suppressed:
        return (
            ResultRow(
                group_key={},
                values={agg.alias: None},
                suppressed=True,
                suppression_reason="low_count",
                noise_level="dominated",
            ),
            {},
        )

    values_alias = f"{agg.alias}{QUANTILE_VALUES_SUFFIX}"
    sample = raw.get(values_alias) or []
    if not sample:
        # No rows matched the WHERE clause but the noisy-count suppression
        # did not fire — return the midpoint of the bounds as a defensible
        # "no-signal" answer. Avoids leaking the exact count=0 fact.
        mid = float(cc.configured_min) + 0.5 * (
            float(cc.configured_max) - float(cc.configured_min)
        )
        estimate = mid
    else:
        estimate = exponential_quantile(
            sorted_clipped_values=list(sample),
            q=float(agg.q),
            lower=float(cc.configured_min),
            upper=float(cc.configured_max),
            epsilon=epsilon_query,
            rng=rng,
        )

    result_row = ResultRow(
        group_key={},
        values={agg.alias: float(estimate)},
        suppressed=False,
        suppression_reason=None,
        noise_level="medium",
    )
    # Report Δu = 1 (utility sensitivity) so the authoritative accountant
    # and the decision log see a sensible value, symmetrical with the
    # scalar path. The data-range (U−L) lives in ``noise_scale`` on the
    # column metadata, not here.
    return result_row, {agg.alias: 1.0}


# ─── Accountant event builder (Phase 3c) ─────────────────────────────────────


def _is_quantile_query(parsed: ParsedQuery) -> bool:
    """True iff this query is a MEDIAN/QUANTILE — exponential-mechanism path."""
    return any(a.func in ("median", "quantile") for a in parsed.aggregations)


def _build_mechanism_events(
    *,
    parsed: ParsedQuery,
    epsilon_query: float,
    epsilon_test: float,
    mechanism: str = "laplace",
    delta: float = 0.0,
) -> list[shadow_accountant.MechanismEvent]:
    """Enumerate the mechanism events the pipeline will invoke for one query.

    Composition depends only on the per-event ε (Laplace / exponential)
    or ε/δ (Gaussian); the noise multipliers are sensitivity-independent
    when the scale carries Δ proportionally. That means this helper can
    run BEFORE DuckDB execution — we don't need per-row sensitivities to
    decide the authoritative charge.

    The noisy suppression threshold is ALWAYS a Laplace event, even for
    Gaussian / exponential queries, because the pipeline uses a
    Laplace(0, 1/ε_test) test internally. Only aggregation events carry
    the request-level mechanism + δ.
    """
    events: list[shadow_accountant.MechanismEvent] = [
        shadow_accountant.MechanismEvent(
            mechanism="laplace", sensitivity=1.0, epsilon=epsilon_test
        )
    ]
    agg_delta: Optional[float] = delta if mechanism == "gaussian" else None
    for _agg in parsed.aggregations:
        events.append(
            shadow_accountant.MechanismEvent(
                mechanism=mechanism,
                sensitivity=1.0,
                epsilon=epsilon_query,
                delta=agg_delta,
            )
        )
    return events


# ─── Shadow accounting helper (Phase 3b) ─────────────────────────────────────


def _emit_shadow_accounting(
    *,
    parsed: ParsedQuery,
    sensitivity_map: dict[str, float],
    epsilon_query: float,
    epsilon_test: float,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    query_id: str,
    requested_epsilon: float,
    effective_epsilon: float,
    simulated: bool,
    mechanism: str = "laplace",
    delta: float = 0.0,
) -> None:
    """Build the mechanism-event list for this query and hand it to the
    shadow accountant. Pure book-keeping — wrapped so any failure is
    swallowed inside ``shadow_accountant.record_query``."""
    events: list[shadow_accountant.MechanismEvent] = [
        # Noisy suppression threshold — one Laplace(1, ε_test) per query.
        shadow_accountant.MechanismEvent(
            mechanism="laplace",
            sensitivity=1.0,
            epsilon=epsilon_test,
        )
    ]
    agg_delta: Optional[float] = delta if mechanism == "gaussian" else None
    for agg in parsed.aggregations:
        events.append(
            shadow_accountant.MechanismEvent(
                mechanism=mechanism,
                sensitivity=float(sensitivity_map.get(agg.alias, 1.0)),
                epsilon=epsilon_query,
                delta=agg_delta,
            )
        )
    shadow_accountant.record_query(
        tenant_id=tenant_id,
        user_id=user_id,
        dataset_id=dataset_id,
        query_id=query_id,
        request_id=request_context.get_request_id(),
        requested_epsilon=requested_epsilon,
        effective_epsilon=effective_epsilon,
        mechanism_events=events,
        simulated=simulated,
    )


# ─── Public entry point ───────────────────────────────────────────────────────


def run_dp_query(
    request: QueryRequest,
    *,
    tenant_id: str = "default",
    user_id: str = "anonymous",
    role: str = ROLE_ANALYST,
    query_id: str | None = None,
    simulated: bool = False,
) -> QueryResultEnvelope:
    """Execute a DP query and return a QueryResultEnvelope.

    Raises:
        QueryParseError        — SQL does not match the MVP subset
        QueryValidationError   — query violates dataset policy
        PolicyViolationError   — governance rejection (caller maps to 403)
        BudgetExhaustedError   — not enough budget (caller maps to HTTP 402)
        Exception              — DuckDB execution error (propagated)

    ``role`` defaults to ``ANALYST`` so legacy callers (scripts, tests
    that pre-date the role parameter) behave as if they were an analyst
    — governance still applies to them. The API layer passes the
    caller's actual role from :class:`app.deps.Identity`.
    """
    t_start = time.monotonic()
    if query_id is None:
        query_id = str(uuid.uuid4())

    # ── Dataset lookup ────────────────────────────────────────────────────────
    cfg = DATASETS.get(request.dataset_id)
    if cfg is None:
        raise QueryValidationError(f"Dataset '{request.dataset_id}' not found")

    # ── Parse ─────────────────────────────────────────────────────────────────
    parsed = parse_sql(request.query.sql)

    # ── Validate ──────────────────────────────────────────────────────────────
    _validate(parsed, cfg)

    # Apply sensitivity hints (override column bounds if provided)
    col_map_mut = {c.name: c for c in cfg.columns}
    for col_name, hint in (request.query.sensitivity_hints or {}).items():
        if col_name in col_map_mut:
            import dataclasses
            col_map_mut[col_name] = dataclasses.replace(
                col_map_mut[col_name],
                configured_min=hint.min,
                configured_max=hint.max,
            )
    if request.query.sensitivity_hints:
        import dataclasses
        cfg = dataclasses.replace(cfg, columns=list(col_map_mut.values()))

    # ── Resolve mechanism + δ (Phase 3d / 3e) ─────────────────────────────────
    # "auto" collapses to Laplace for scalar aggregations (pure ε-DP) or
    # to "exponential" for MEDIAN / QUANTILE (Phase 3e — choice is
    # driven by the aggregation, not a caller flag). Gaussian is opt-in
    # and requires a caller-supplied δ ∈ (0, 1). For quantile queries,
    # the caller MUST NOT request an explicit Laplace / Gaussian
    # mechanism — quantile is not a noised-scalar aggregation and
    # silently overriding would hide the semantic change.
    raw_mechanism = request.privacy.mechanism
    is_quantile = _is_quantile_query(parsed)
    if is_quantile:
        if raw_mechanism not in ("auto", "exponential"):
            raise QueryValidationError(
                f"MEDIAN / QUANTILE uses the exponential mechanism; "
                f"privacy.mechanism={raw_mechanism!r} is incompatible. "
                f"Use 'auto' (or omit the field)."
            )
        resolved_mechanism = "exponential"
    elif raw_mechanism == "exponential":
        raise QueryValidationError(
            "privacy.mechanism='exponential' is only valid for MEDIAN / "
            "QUANTILE queries."
        )
    else:
        resolved_mechanism = "laplace" if raw_mechanism == "auto" else raw_mechanism
    raw_delta = request.privacy.delta
    if resolved_mechanism == "gaussian":
        if raw_delta is None:
            raise QueryValidationError(
                "Gaussian mechanism requires a positive delta in privacy.delta"
            )
        if not (0.0 < float(raw_delta) < 1.0):
            raise QueryValidationError(
                f"delta must be in (0, 1), got {raw_delta}"
            )
        query_delta = float(raw_delta)
    else:
        # Laplace / exponential ignore δ but must still reject nonsense
        # values if the caller supplied one (guards against operator
        # confusion). Exponential is pure ε-DP → δ_spent = 0.
        if raw_delta is not None and not (0.0 <= float(raw_delta) < 1.0):
            raise QueryValidationError(
                f"delta must be in [0, 1), got {raw_delta}"
            )
        query_delta = 0.0

    # Phase 3e: validate quantile-specific shape early so the caller gets
    # a 400 instead of a later ValueError from the mechanism. Dataset
    # allow-list and column bounds are checked in ``_validate`` and
    # ``rewrite_quantile_query`` respectively; q-range is our job.
    if is_quantile:
        for agg in parsed.aggregations:
            if agg.func in ("median", "quantile"):
                if agg.q is None or not (0.0 < float(agg.q) < 1.0):
                    raise QueryValidationError(
                        f"{agg.func.upper()} requires a quantile in (0, 1), "
                        f"got {agg.q!r}"
                    )

    # ── Effective epsilon ─────────────────────────────────────────────────────
    effective_eps = _effective_epsilon(request.privacy.epsilon)

    # Split the allocation: ε_test (suppression threshold) + ε_query (Laplace).
    # If there isn't enough budget left for a non-trivial ε_query, reject.
    if effective_eps <= EPSILON_TEST:
        raise QueryValidationError(
            f"Requested epsilon ({request.privacy.epsilon}) snaps to "
            f"{effective_eps}, which is not greater than the fixed "
            f"epsilon_test={EPSILON_TEST} reserved for the suppression "
            f"threshold. Choose a bin above {EPSILON_TEST}."
        )
    epsilon_query = effective_eps - EPSILON_TEST

    # ── Governance check (Phase 3f) ───────────────────────────────────────────
    # Enforces per-role column allow/deny, per-column ε-per-query caps,
    # and per-role daily ε quotas BEFORE we reserve budget or advance the
    # RDP event history. ADMIN bypasses all checks. Simulations are free
    # and do not charge the daily quota — skip to preserve the existing
    # "honest preview" behaviour; the real execute path will still reject.
    if not simulated:
        evaluate_query_policy(
            tenant_id=tenant_id,
            user_id=user_id,
            role=role,
            dataset_id=request.dataset_id,
            query_id=query_id,
            parsed=parsed,
            effective_epsilon=effective_eps,
        )

    # ── Authoritative accountant decision (Phase 3c) ──────────────────────────
    # Under mode=sequential/shadow this returns ``charge == effective_eps``
    # and is cheap. Under mode=rdp this composes RDP over the scope's
    # committed-event history to derive the marginal charge. A failure
    # here in mode=rdp raises AuthoritativeAccountantError — FAIL CLOSED
    # (the API layer maps it to 5xx). Simulated queries skip the
    # decision entirely: they neither charge nor advance history.
    accountant_events = _build_mechanism_events(
        parsed=parsed,
        epsilon_query=epsilon_query,
        epsilon_test=EPSILON_TEST,
        mechanism=resolved_mechanism,
        delta=query_delta,
    )
    decision: authoritative.AccountantDecision | None = None
    if not simulated:
        decision = authoritative.decide_charge(
            tenant_id=tenant_id,
            user_id=user_id,
            dataset_id=request.dataset_id,
            query_id=query_id,
            effective_epsilon=effective_eps,
            events=accountant_events,
            mechanism_type=resolved_mechanism,  # type: ignore[arg-type]
            delta=query_delta,
        )

    # ── Reserve budget (skipped for simulations — no budget charged) ──────────
    charge_eps = decision.charge_epsilon if decision is not None else effective_eps
    if not simulated:
        try:
            reserve(
                tenant_id,
                user_id,
                request.dataset_id,
                query_id,
                effective_eps,
                charge_epsilon=charge_eps,
                accountant_mode=decision.mode,  # type: ignore[union-attr]
                mechanism_type=decision.mechanism_type,  # type: ignore[union-attr]
                delta_spent=decision.delta_spent,  # type: ignore[union-attr]
            )
        except Exception:
            # Reservation failed (e.g. BudgetExhaustedError). Release
            # the pending events in the authoritative accountant so
            # subsequent queries don't see them in the composition
            # history.
            authoritative.rollback_events(
                tenant_id=tenant_id,
                user_id=user_id,
                dataset_id=request.dataset_id,
                query_id=query_id,
            )
            raise

    try:
        # ── Rewrite SQL ───────────────────────────────────────────────────────
        rewritten_sql, query_rewritten = rewrite(parsed, cfg)

        # ── Execute ───────────────────────────────────────────────────────────
        raw_rows = run_sql(rewritten_sql)

        # ── Apply DP per row ──────────────────────────────────────────────────
        min_group_size = request.options.min_group_size
        rng = _make_query_rng()

        result_rows: list[ResultRow] = []
        sensitivity_map: dict[str, float] = {}

        for raw in raw_rows:
            if is_quantile:
                row, sens = _process_quantile_row(
                    raw,
                    parsed,
                    cfg,
                    epsilon_query,
                    EPSILON_TEST,
                    min_group_size,
                    rng,
                )
            else:
                row, sens = _process_row(
                    raw,
                    parsed,
                    cfg,
                    epsilon_query,
                    EPSILON_TEST,
                    min_group_size,
                    rng,
                    mechanism=resolved_mechanism,
                    delta=query_delta,
                )
            result_rows.append(row)
            sensitivity_map.update(sens)

        # ── Commit budget (skipped for simulations) ───────────────────────────
        if not simulated:
            commit(query_id, charge_eps)
            authoritative.commit_events(
                tenant_id=tenant_id,
                user_id=user_id,
                dataset_id=request.dataset_id,
                query_id=query_id,
                charge_epsilon=charge_eps,
            )

    except Exception:
        if not simulated:
            rollback(query_id)
            authoritative.rollback_events(
                tenant_id=tenant_id,
                user_id=user_id,
                dataset_id=request.dataset_id,
                query_id=query_id,
            )
        raise

    # ── Structured decision log (Phase 3c) ────────────────────────────────────
    # Emitted post-commit so the record reflects the authoritative
    # charge that actually moved the ledger.
    if decision is not None:
        authoritative.log_decision(
            decision,
            tenant_id=tenant_id,
            user_id=user_id,
            dataset_id=request.dataset_id,
            query_id=query_id,
            request_id=request_context.get_request_id(),
            requested_epsilon=request.privacy.epsilon,
            effective_epsilon=effective_eps,
        )

    # ── Shadow (RDP) accounting — Phase 3b diagnostic channel ────────────────
    # Still runs in every non-simulated query when ``enable_rdp_shadow``
    # is on — the authoritative decision log is separate and does not
    # replace it. In mode=rdp the shadow logs are redundant but
    # harmless; operators can flip ENABLE_RDP_SHADOW=false to silence.
    _emit_shadow_accounting(
        parsed=parsed,
        sensitivity_map=sensitivity_map,
        epsilon_query=epsilon_query,
        epsilon_test=EPSILON_TEST,
        tenant_id=tenant_id,
        user_id=user_id,
        dataset_id=request.dataset_id,
        query_id=query_id,
        requested_epsilon=request.privacy.epsilon,
        effective_epsilon=effective_eps,
        simulated=simulated,
        mechanism=resolved_mechanism,
        delta=query_delta,
    )

    suppressed_count = sum(1 for r in result_rows if r.suppressed)

    # ── Metrics ───────────────────────────────────────────────────────────────
    status_label = "simulated" if simulated else "completed"
    app_metrics.QUERIES_TOTAL.labels(status=status_label).inc()
    if not simulated:
        app_metrics.EPSILON_SPENT_TOTAL.inc(charge_eps)
    if suppressed_count:
        app_metrics.SUPPRESSED_ROWS_TOTAL.inc(suppressed_count)

    # ── Build noise metadata ──────────────────────────────────────────────────
    # Compute representative absolute value per column from non-suppressed rows
    # so that SNR reflects actual data magnitude rather than defaulting to 0.
    col_rep_vals: dict[str, list[float]] = {}
    for row in result_rows:
        if not row.suppressed:
            for alias, val in row.values.items():
                if val is not None:
                    col_rep_vals.setdefault(alias, []).append(abs(float(val)))

    col_map_for_meta = {c.name: c for c in cfg.columns}
    col_noise: dict[str, ColumnNoiseMetadata] = {}
    for agg in parsed.aggregations:
        sens = sensitivity_map.get(agg.alias, 1.0)
        rep_list = col_rep_vals.get(agg.alias, [])
        rep_true = sum(rep_list) / len(rep_list) if rep_list else 0.0
        if resolved_mechanism == "gaussian":
            noise_scale = (
                sens * math.sqrt(2.0 * math.log(1.25 / query_delta)) / epsilon_query
            )
            col_noise[agg.alias] = build_gaussian_column_metadata_with_sensitivity(
                noise_scale=noise_scale,
                sensitivity=sens,
                true_value=rep_true,
            )
        elif resolved_mechanism == "exponential":
            # Phase 3e — range-bounded uncertainty, not additive. The
            # column bounds drive the honest worst-case CI half-width,
            # not a Laplace/Gaussian σ. Column bounds are guaranteed by
            # the quantile rewriter (``rewrite_quantile_query`` rejects
            # unbounded columns up-front).
            assert agg.column is not None
            cc = col_map_for_meta[agg.column]
            assert cc.configured_min is not None and cc.configured_max is not None
            col_noise[agg.alias] = build_exponential_column_metadata(
                lower=float(cc.configured_min),
                upper=float(cc.configured_max),
                epsilon_query=epsilon_query,
            )
        else:
            noise_scale = sens / epsilon_query
            col_noise[agg.alias] = build_laplace_column_metadata_with_sensitivity(
                noise_scale=noise_scale,
                sensitivity=sens,
                true_value=rep_true,
            )

    noise_metadata = NoiseMetadata(
        mechanism=resolved_mechanism,  # type: ignore[arg-type]
        composition_method="sequential",
        columns=col_noise,
    )

    elapsed_ms = int((time.monotonic() - t_start) * 1000)

    query_result = QueryResult(
        rows=result_rows,
        total_rows=len(result_rows),
        suppressed_row_count=suppressed_count,
        noise_metadata=noise_metadata,
    )

    # Under mode=rdp, ``charge_eps`` is the RDP-composition delta (what
    # actually moved the ledger); under sequential/shadow it equals
    # ``effective_eps``. The ``composition_method`` field stays at
    # ``"sequential"`` because the Literal is part of the stable API
    # contract — operators read the true authoritative mode from the
    # ``accountant_decision`` structured log.
    # Simulated queries: δ_spent reflects the δ the caller would have
    # been charged (Gaussian queries consume δ even in simulation since
    # the caller sees the same ε/δ trade-off we'd apply live).
    if decision is not None:
        reported_delta = decision.delta_spent
    elif simulated and resolved_mechanism == "gaussian":
        reported_delta = query_delta
    else:
        reported_delta = 0.0

    # Phase 3-stab C5: surface the split that was previously hidden in
    # code. ε_test is a fixed tax; ε_query is what actually scales with
    # the requested ε. Simulations charge nothing, so both components
    # are 0. Cache-hits (handled elsewhere) also report 0/0.
    accounting = PrivacyAccounting(
        requested_epsilon=request.privacy.epsilon,
        effective_epsilon=effective_eps,
        epsilon_spent=0.0 if simulated else charge_eps,
        delta_spent=reported_delta,
        mechanism_used=resolved_mechanism,  # type: ignore[arg-type]
        composition_method="sequential",
        from_cache=False,
        epsilon_test_spent=0.0 if simulated else EPSILON_TEST,
        epsilon_query_spent=0.0 if simulated else max(0.0, charge_eps - EPSILON_TEST),
    )

    query_meta = QueryMetadata(
        execution_time_ms=elapsed_ms,
        rows_scanned=cfg.row_count_approx,
        sensitivity_computed=sensitivity_map,
        query_rewritten=query_rewritten,
        outlier_records_excluded=0,
    )

    budget_snapshot = _build_budget_snapshot(tenant_id, user_id)

    return QueryResultEnvelope(
        query_id=query_id,
        status="completed",
        simulated=simulated,
        cached=False,
        cache_expires_at=None,
        result=query_result,
        privacy_accounting=accounting,
        budget=budget_snapshot,
        attack_flags=[],
        query_metadata=query_meta,
        simulation=None,
    )
