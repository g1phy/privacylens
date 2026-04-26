"""
POST /v1/queries          — synchronous DP query execution
POST /v1/queries/simulate — simulation with result cache

Async path (async=true):
  Immediately reserves budget and returns a pending QueryResultEnvelope.
  A background task runs the actual DP computation and pushes WebSocket events:
    query_progress (queued → running → noise_injection → post_processing)
    query_completed  — on success
    query_failed     — on execution error
    query_rejected   — on budget exhaustion
  Budget updates are broadcast on the "budget" WS channel after every commit.

Attack detection runs on every real (non-simulated) query and embeds flags
in the result envelope and the audit log.

Identity: all calls resolve the caller via `get_current_identity` (headers
today; JWT later). The ledger is reserved/committed against the caller's
(tenant_id, user_id, dataset_id) ledger row — two different users cannot
spend each other's budget.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException

from app.config import settings
from app.core import audit_store, query_cache, redis_client
from app.core import metrics as app_metrics
from app.core import sentry as sentry_mod
from app.core.attack import detector as attack_detector
from app.core.rbac import require_query_access
from app.core.budget.ledger import (
    BudgetExhaustedError,
    get_snapshot,
    reserve,
    rollback,
)
from app.core.dp_engine.pipeline import (
    AuthoritativeAccountantError,
    PolicyViolationError,
    QueryValidationError,
    run_dp_query,
)
from app.core.query.parser import QueryParseError
from app.deps import Identity
from app.models.schemas import (
    AttackFlag,
    BudgetScopeDetail,
    BudgetSnapshot,
    DatasetBudget,
    PrivacyAccounting,
    QueryMetadata,
    QueryRequest,
    QueryResultEnvelope,
    SimulationExtension,
)
from app.ws.hub import manager

router = APIRouter(tags=["queries"])
logger = logging.getLogger(__name__)


# ─── Simulation cache ─────────────────────────────────────────────────────────
# Redis-backed when REDIS_URL is configured and reachable; falls back to a
# per-process dict so tests and single-replica dev keep working. TTL is
# settings.sim_cache_ttl_seconds (default 600).
_SIM_CACHE_KEY_PREFIX = f"{redis_client.KEY_PREFIX}sim:"
_SIM_CACHE_LOCAL: dict[str, tuple[str, float]] = {}  # fingerprint → (json, expires_at_monotonic)


def reset_sim_cache_for_testing() -> None:
    _SIM_CACHE_LOCAL.clear()


def _sim_fingerprint(tenant_id: str, user_id: str, dataset_id: str, sql: str, eps: float) -> str:
    raw = f"{tenant_id}:{user_id}:{dataset_id}:{sql}:{eps}"
    return hashlib.sha256(raw.encode()).hexdigest()


async def _sim_cache_get(fingerprint: str) -> QueryResultEnvelope | None:
    client = redis_client.get_client()
    if client is not None:
        try:
            raw = await client.get(_SIM_CACHE_KEY_PREFIX + fingerprint)
            if raw is None:
                return None
            return QueryResultEnvelope.model_validate_json(raw)
        except Exception as exc:
            logger.warning("Redis sim-cache GET failed (%s); falling back to local", exc)

    entry = _SIM_CACHE_LOCAL.get(fingerprint)
    if entry is None:
        return None
    raw, expires_at = entry
    if asyncio.get_event_loop().time() >= expires_at:
        _SIM_CACHE_LOCAL.pop(fingerprint, None)
        return None
    return QueryResultEnvelope.model_validate_json(raw)


async def _sim_cache_put(fingerprint: str, envelope: QueryResultEnvelope) -> None:
    payload = envelope.model_dump_json(by_alias=True)
    ttl = int(settings.sim_cache_ttl_seconds)
    client = redis_client.get_client()
    if client is not None:
        try:
            await client.setex(_SIM_CACHE_KEY_PREFIX + fingerprint, ttl, payload)
            return
        except Exception as exc:
            logger.warning("Redis sim-cache SETEX failed (%s); falling back to local", exc)
    _SIM_CACHE_LOCAL[fingerprint] = (payload, asyncio.get_event_loop().time() + ttl)


def _build_budget_snapshot(tenant_id: str, user_id: str) -> BudgetSnapshot:
    raw = get_snapshot(tenant_id, user_id)
    g = raw["global"]
    return BudgetSnapshot(
        **{"global": BudgetScopeDetail(
            total=g["total"], consumed=g["consumed"],
            reserved=g["reserved"], remaining=g["remaining"],
        )},
        datasets=[
            DatasetBudget(
                dataset_id=d["dataset_id"], total=d["total"],
                consumed=d["consumed"], reserved=d["reserved"], remaining=d["remaining"],
            )
            for d in raw["datasets"]
        ],
        budget_exhausted=raw["budget_exhausted"],
    )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ─── WS helpers ───────────────────────────────────────────────────────────────

async def _push_budget_update(envelope: QueryResultEnvelope) -> None:
    event = {
        "type": "budget_update",
        "timestamp": _now_iso(),
        "trigger": "query_completed",
        "query_id": envelope.query_id,
        "epsilon_delta": envelope.privacy_accounting.epsilon_spent,
        "budget": envelope.budget.model_dump(by_alias=True),
    }
    await manager.broadcast("budget", event)


async def _push_progress(query_id: str, pct: float, phase: str) -> None:
    await manager.broadcast_query(query_id, {
        "type": "query_progress",
        "query_id": query_id,
        "timestamp": _now_iso(),
        "progress_pct": pct,
        "phase": phase,
        "estimated_completion_at": None,
    })


# ─── Shared post-execution logic ──────────────────────────────────────────────

async def _run_attack_and_audit(
    envelope: QueryResultEnvelope,
    body: QueryRequest,
    identity: Identity,
) -> QueryResultEnvelope:
    """Run attack detector, record audit, store result. Returns (possibly updated) envelope."""
    fingerprint = _sim_fingerprint(
        identity.tenant_id, identity.user_id,
        body.dataset_id, body.query.sql,
        envelope.privacy_accounting.effective_epsilon,
    )
    flags: list[AttackFlag] = await attack_detector.check_and_record(
        identity.tenant_id, identity.user_id,
        body.dataset_id, envelope.query_id, body.query.sql,
    )
    if flags:
        envelope = envelope.model_copy(update={"attack_flags": flags})

    audit_store.record_query(
        query_id=envelope.query_id,
        dataset_id=body.dataset_id,
        epsilon_spent=envelope.privacy_accounting.epsilon_spent,
        query_fingerprint=fingerprint,
        attack_flags=flags,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
    )
    audit_store.store_result(
        envelope.query_id,
        envelope,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        dataset_id=body.dataset_id,
    )
    return envelope


# ─── Async background task ────────────────────────────────────────────────────

async def _run_async_query(
    query_id: str,
    body: QueryRequest,
    identity: Identity,
) -> None:
    """Background task: execute DP query and push WS events."""
    sentry_mod.attach_query_id(query_id)
    await _push_progress(query_id, 10, "queued")
    await asyncio.sleep(0.15)
    await _push_progress(query_id, 40, "running")

    try:
        # reserve() inside run_dp_query is idempotent for this query_id
        envelope = run_dp_query(
            body,
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            role=identity.role,
            query_id=query_id,
        )

        await _push_progress(query_id, 80, "noise_injection")
        envelope = await _run_attack_and_audit(envelope, body, identity)
        await _push_progress(query_id, 95, "post_processing")

        # Push completion event on the per-query channel
        await manager.broadcast_query(query_id, {
            "type": "query_completed",
            "query_id": query_id,
            "timestamp": _now_iso(),
            "result": envelope.model_dump(by_alias=True),
        })
        # Push budget update on the global budget channel
        await _push_budget_update(envelope)

        # Emit attack flag events if any
        for flag in envelope.attack_flags:
            await manager.broadcast("budget", {
                "type": "attack_flag_raised",
                "timestamp": _now_iso(),
                "query_id": query_id,
                "flag": flag.model_dump(),
            })

    except BudgetExhaustedError as exc:
        rollback(query_id)
        app_metrics.QUERIES_TOTAL.labels(status="rejected").inc()
        audit_store.record_query(
            query_id=query_id,
            dataset_id=body.dataset_id,
            epsilon_spent=0.0,
            query_fingerprint=_sim_fingerprint(
                identity.tenant_id, identity.user_id,
                body.dataset_id, body.query.sql, 0.0,
            ),
            attack_flags=[],
            event_type="query_rejected",
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
        )
        await manager.broadcast_query(query_id, {
            "type": "query_rejected",
            "query_id": query_id,
            "timestamp": _now_iso(),
            "reason": "budget_exhausted",
            "error": {
                "error": "BUDGET_EXHAUSTED",
                "message": str(exc),
                "details": {},
                "request_id": query_id,
            },
            "epsilon_rolled_back": 0.0,
        })
    except Exception as exc:
        rollback(query_id)
        app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
        sentry_mod.capture_exception(exc)
        audit_store.record_query(
            query_id=query_id,
            dataset_id=body.dataset_id,
            epsilon_spent=0.0,
            query_fingerprint=_sim_fingerprint(
                identity.tenant_id, identity.user_id,
                body.dataset_id, body.query.sql, 0.0,
            ),
            attack_flags=[],
            event_type="query_failed",
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
        )
        await manager.broadcast_query(query_id, {
            "type": "query_failed",
            "query_id": query_id,
            "timestamp": _now_iso(),
            "error": {
                "error": "EXECUTION_FAILED",
                "message": str(exc),
                "details": {},
                "request_id": query_id,
            },
            "epsilon_rolled_back": 0.0,
        })


# ─── POST /v1/queries ─────────────────────────────────────────────────────────


@router.post("/queries", response_model=QueryResultEnvelope)
async def execute_query(
    body: QueryRequest,
    background_tasks: BackgroundTasks,
    identity: Identity = Depends(require_query_access),
) -> QueryResultEnvelope:
    """Execute an aggregation query with Laplace DP.

    When async=true: reserves budget immediately, returns a pending response,
    and runs the DP computation in the background with WS progress events.

    When async=false (default): blocks until completion and returns the full result.
    """
    if body.options.async_query:
        return await _execute_async(body, background_tasks, identity)
    return await _execute_sync(body, identity)


async def _execute_async(
    body: QueryRequest,
    background_tasks: BackgroundTasks,
    identity: Identity,
) -> QueryResultEnvelope:
    from app.core.budget import authoritative
    from app.core.dp_engine.pipeline import (
        EPSILON_TEST,
        _build_mechanism_events,
        _effective_epsilon,
    )
    from app.core.query.parser import parse_sql

    query_id = str(uuid.uuid4())
    effective_eps = _effective_epsilon(body.privacy.epsilon)

    # Reject up-front so the async path doesn't reserve budget for a query
    # that run_dp_query will refuse (keeps HTTP status consistent with sync).
    if effective_eps <= EPSILON_TEST:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Requested epsilon ({body.privacy.epsilon}) snaps to "
                f"{effective_eps}, which is not greater than the fixed "
                f"epsilon_test={EPSILON_TEST} reserved for the suppression "
                f"threshold. Choose a bin above {EPSILON_TEST}."
            ),
        )

    # Phase 3c: even the async-path pre-reserve must go through the
    # authoritative accountant so the txn row is tagged with the actual
    # mode and the charge matches what ``run_dp_query`` will use. Parse
    # failures here surface as HTTP 400 instead of a WS failure later,
    # matching sync semantics.
    try:
        parsed = parse_sql(body.query.sql)
    except QueryParseError as exc:
        app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Phase 3d / 3e: resolve mechanism + δ identically to the sync
    # pipeline so the ledger row is tagged correctly and Gaussian /
    # exponential requests fail fast.
    raw_mechanism = body.privacy.mechanism
    is_quantile = any(a.func in ("median", "quantile") for a in parsed.aggregations)
    if is_quantile:
        if raw_mechanism not in ("auto", "exponential"):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"MEDIAN / QUANTILE uses the exponential mechanism; "
                    f"privacy.mechanism={raw_mechanism!r} is incompatible. "
                    f"Use 'auto' (or omit the field)."
                ),
            )
        resolved_mechanism = "exponential"
    elif raw_mechanism == "exponential":
        raise HTTPException(
            status_code=400,
            detail=(
                "privacy.mechanism='exponential' is only valid for "
                "MEDIAN / QUANTILE queries."
            ),
        )
    else:
        resolved_mechanism = "laplace" if raw_mechanism == "auto" else raw_mechanism
    raw_delta = body.privacy.delta
    if resolved_mechanism == "gaussian":
        if raw_delta is None:
            raise HTTPException(
                status_code=400,
                detail="Gaussian mechanism requires a positive delta in privacy.delta",
            )
        if not (0.0 < float(raw_delta) < 1.0):
            raise HTTPException(
                status_code=400,
                detail=f"delta must be in (0, 1), got {raw_delta}",
            )
        query_delta = float(raw_delta)
    else:
        if raw_delta is not None and not (0.0 <= float(raw_delta) < 1.0):
            raise HTTPException(
                status_code=400,
                detail=f"delta must be in [0, 1), got {raw_delta}",
            )
        query_delta = 0.0

    if is_quantile:
        if parsed.group_by_cols:
            raise HTTPException(
                status_code=400,
                detail=(
                    "MEDIAN / QUANTILE with GROUP BY is not supported: the "
                    "exponential mechanism would need to be run per group "
                    "with a per-group ε budget split. Run the query without "
                    "GROUP BY, or split into separate queries per group."
                ),
            )
        if len(parsed.aggregations) > 1:
            raise HTTPException(
                status_code=400,
                detail=(
                    "MEDIAN / QUANTILE cannot be combined with other "
                    "aggregations in a single query. Split into separate "
                    "queries."
                ),
            )
        for agg in parsed.aggregations:
            if agg.func in ("median", "quantile"):
                if agg.q is None or not (0.0 < float(agg.q) < 1.0):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"{agg.func.upper()} requires a quantile in "
                            f"(0, 1), got {agg.q!r}"
                        ),
                    )
    # Phase 3f: governance check before the authoritative accountant so a
    # policy rejection on the async path doesn't leak an RDP event or a
    # ledger reservation. The evaluator records a query_policy_rejected
    # audit event before raising.
    try:
        from app.core.governance import evaluate_query_policy
        evaluate_query_policy(
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            role=identity.role,
            dataset_id=body.dataset_id,
            query_id=query_id,
            parsed=parsed,
            effective_epsilon=effective_eps,
        )
    except PolicyViolationError as exc:
        app_metrics.QUERIES_TOTAL.labels(status="rejected").inc()
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    accountant_events = _build_mechanism_events(
        parsed=parsed,
        epsilon_query=effective_eps - EPSILON_TEST,
        epsilon_test=EPSILON_TEST,
        mechanism=resolved_mechanism,
        delta=query_delta,
    )
    try:
        decision = authoritative.decide_charge(
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            dataset_id=body.dataset_id,
            query_id=query_id,
            effective_epsilon=effective_eps,
            events=accountant_events,
            mechanism_type=resolved_mechanism,
            delta=query_delta,
        )
    except AuthoritativeAccountantError as exc:
        app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
        sentry_mod.capture_exception(exc)
        raise HTTPException(
            status_code=503,
            detail=f"Authoritative accountant unavailable: {exc}",
        ) from exc

    try:
        reserve(
            identity.tenant_id,
            identity.user_id,
            body.dataset_id,
            query_id,
            effective_eps,
            charge_epsilon=decision.charge_epsilon,
            accountant_mode=decision.mode,
            mechanism_type=decision.mechanism_type,
            delta_spent=decision.delta_spent,
        )
    except BudgetExhaustedError as exc:
        authoritative.rollback_events(
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            dataset_id=body.dataset_id,
            query_id=query_id,
        )
        app_metrics.QUERIES_TOTAL.labels(status="rejected").inc()
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except (QueryParseError, QueryValidationError) as exc:
        authoritative.rollback_events(
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            dataset_id=body.dataset_id,
            query_id=query_id,
        )
        app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    budget_snapshot = _build_budget_snapshot(identity.tenant_id, identity.user_id)

    pending = QueryResultEnvelope(
        query_id=query_id,
        status="pending",
        simulated=False,
        cached=False,
        cache_expires_at=None,
        result=None,
        privacy_accounting=PrivacyAccounting(
            requested_epsilon=body.privacy.epsilon,
            effective_epsilon=effective_eps,
            epsilon_spent=0.0,
            delta_spent=decision.delta_spent,
            mechanism_used=resolved_mechanism,  # type: ignore[arg-type]
            composition_method="sequential",
            from_cache=False,
            # Pending envelope — no epsilon is reported as "spent" yet;
            # the background task will produce the final accounting.
            epsilon_test_spent=0.0,
            epsilon_query_spent=0.0,
        ),
        budget=budget_snapshot,
        attack_flags=[],
        query_metadata=QueryMetadata(
            execution_time_ms=0,
            rows_scanned=0,
            sensitivity_computed={},
            query_rewritten=False,
            outlier_records_excluded=0,
        ),
        simulation=None,
    )

    audit_store.store_result(
        query_id,
        pending,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        dataset_id=body.dataset_id,
    )
    background_tasks.add_task(_run_async_query, query_id, body, identity)
    return pending


def _cache_fingerprint(body: QueryRequest, identity: Identity) -> str:
    """Canonical cache identity for a sync query request.

    Keyed on the REQUESTED mechanism (not the pipeline-resolved one) so a
    later operator flag-flip that changes auto-resolution can't silently
    return an answer produced under a different mechanism.
    """
    return query_cache.compute_fingerprint(
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        dataset_id=body.dataset_id,
        sql=body.query.sql,
        mechanism=body.privacy.mechanism,
        epsilon=body.privacy.epsilon,
        delta=body.privacy.delta,
    )


def _build_cache_hit_envelope(
    cached: QueryResultEnvelope,
    expires_at,  # datetime
    tenant_id: str,
    user_id: str,
    attack_flags: list[AttackFlag] | None = None,
) -> QueryResultEnvelope:
    """Wrap a cached envelope for return on a cache hit.

    Always produces a fresh ``query_id`` — every HTTP response is a
    distinct audit-log event even when it reuses the noisy answer.
    The budget snapshot is re-read from the ledger because the caller's
    remaining budget may have moved since the original execution.
    Privacy accounting is zeroed: the cache hit charges nothing.

    Phase 3-stab C1: attack detection runs on every cache hit the same way
    it does on a fresh execution — the caller IS making an observable
    query even if the bytes come from cache, so probing / differencing /
    averaging history must be updated and returned.
    """
    budget_snapshot = _build_budget_snapshot(tenant_id, user_id)
    return QueryResultEnvelope(
        query_id=str(uuid.uuid4()),
        status=cached.status,
        simulated=False,
        cached=True,
        cache_expires_at=expires_at.isoformat(),
        result=cached.result,
        privacy_accounting=PrivacyAccounting(
            requested_epsilon=cached.privacy_accounting.requested_epsilon,
            effective_epsilon=cached.privacy_accounting.effective_epsilon,
            epsilon_spent=0.0,
            delta_spent=0.0,
            mechanism_used=cached.privacy_accounting.mechanism_used,
            composition_method=cached.privacy_accounting.composition_method,
            from_cache=True,
            epsilon_test_spent=0.0,
            epsilon_query_spent=0.0,
        ),
        budget=budget_snapshot,
        attack_flags=list(attack_flags or []),
        query_metadata=cached.query_metadata,
        simulation=None,
    )


async def _run_pipeline_and_finalize(
    body: QueryRequest,
    identity: Identity,
) -> QueryResultEnvelope:
    """Run the DP pipeline + attack detection + audit; push WS events.

    Lifted out of ``_execute_sync`` so the cache-miss path and the
    lock-fallback path share one implementation.
    """
    try:
        envelope = run_dp_query(
            body,
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            role=identity.role,
        )
    except PolicyViolationError as exc:
        # Phase 3f: governance rejection. The evaluator already wrote a
        # query_policy_rejected audit event.
        app_metrics.QUERIES_TOTAL.labels(status="rejected").inc()
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except BudgetExhaustedError as exc:
        app_metrics.QUERIES_TOTAL.labels(status="rejected").inc()
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except AuthoritativeAccountantError as exc:
        # Phase 3c: mode=rdp fail-closed path. 503 signals a transient
        # capability failure — never a silent fallback to sequential.
        app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
        sentry_mod.capture_exception(exc)
        raise HTTPException(
            status_code=503,
            detail=f"Authoritative accountant unavailable: {exc}",
        ) from exc
    except (QueryParseError, QueryValidationError) as exc:
        app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
        sentry_mod.capture_exception(exc)
        raise HTTPException(status_code=500, detail=f"Query execution failed: {exc}") from exc
    sentry_mod.attach_query_id(envelope.query_id)

    envelope = await _run_attack_and_audit(envelope, body, identity)

    # Push budget update over WebSocket
    await _push_budget_update(envelope)

    # Emit per-flag attack events
    for flag in envelope.attack_flags:
        await manager.broadcast("budget", {
            "type": "attack_flag_raised",
            "timestamp": _now_iso(),
            "query_id": envelope.query_id,
            "flag": flag.model_dump(),
        })

    return envelope


async def _finalize_cache_hit(
    cached: QueryResultEnvelope,
    expires_at,
    body: QueryRequest,
    identity: Identity,
) -> QueryResultEnvelope:
    """Record audit + WS side-effects for a cache hit.

    Writes a ``query_completed`` audit entry with ``epsilon_spent=0`` so
    Phase 3h privacy reports continue to group events by type and sum ε
    correctly. Pushes a budget_update with ``epsilon_delta=0`` so WS
    subscribers get a clean heartbeat (the budget itself is unchanged).

    Phase 3-stab C1: runs the attack detector so cache-served queries
    still contribute to the probing / differencing history, and any
    flags they raise are recorded in the audit row and broadcast on the
    budget WS channel — identical to the cache-miss path.
    """
    # Fresh query_id for the audit entry + detector history — pre-allocated
    # so the detector records against the same id we return.
    fresh_query_id = str(uuid.uuid4())
    flags: list[AttackFlag] = await attack_detector.check_and_record(
        identity.tenant_id, identity.user_id,
        body.dataset_id, fresh_query_id, body.query.sql,
    )
    envelope = _build_cache_hit_envelope(
        cached,
        expires_at,
        identity.tenant_id,
        identity.user_id,
        attack_flags=flags,
    )
    # Overwrite the uuid inside the envelope builder with the one the
    # detector already saw — keeps the audit log, detector history, and
    # response all agreeing on a single query_id.
    envelope = envelope.model_copy(update={"query_id": fresh_query_id})
    sentry_mod.attach_query_id(envelope.query_id)
    fingerprint = _cache_fingerprint(body, identity)
    audit_store.record_query(
        query_id=envelope.query_id,
        dataset_id=body.dataset_id,
        epsilon_spent=0.0,
        query_fingerprint=fingerprint,
        attack_flags=flags,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
    )
    audit_store.store_result(
        envelope.query_id,
        envelope,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        dataset_id=body.dataset_id,
    )
    await _push_budget_update(envelope)
    for flag in flags:
        await manager.broadcast("budget", {
            "type": "attack_flag_raised",
            "timestamp": _now_iso(),
            "query_id": envelope.query_id,
            "flag": flag.model_dump(),
        })
    return envelope


async def _execute_sync(
    body: QueryRequest,
    identity: Identity,
) -> QueryResultEnvelope:
    # Phase 3-stab C2: run governance BEFORE the cache lookup so a cached
    # answer can never satisfy a request that policy would otherwise
    # reject. An analyst who ran a query legitimately yesterday and had
    # their column deny-rule flipped today must not see stale cached
    # rows. We re-parse the SQL here (cheap — the parser is a recursive
    # descent on a small grammar) and hand the same ParsedQuery to the
    # evaluator the pipeline uses, so rules applied here and inside
    # ``run_dp_query`` can never diverge.
    if settings.query_cache_enabled:
        from app.core.dp_engine.pipeline import _effective_epsilon, EPSILON_TEST
        from app.core.governance import evaluate_query_policy
        from app.core.query.parser import parse_sql

        try:
            parsed = parse_sql(body.query.sql)
        except QueryParseError as exc:
            app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        effective_eps = _effective_epsilon(body.privacy.epsilon)
        # Mirror the pipeline's up-front EPSILON_TEST gate so a cached
        # answer can't mask an under-threshold request. (The pipeline
        # re-enforces on cache miss; this is the cache-hit guard.)
        if effective_eps <= EPSILON_TEST:
            app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Requested epsilon ({body.privacy.epsilon}) snaps to "
                    f"{effective_eps}, which is not greater than the fixed "
                    f"epsilon_test={EPSILON_TEST} reserved for the suppression "
                    f"threshold. Choose a bin above {EPSILON_TEST}."
                ),
            )
        # A fresh pre-cache query_id so the evaluator's audit row on
        # rejection can be correlated with this HTTP request.
        governance_query_id = str(uuid.uuid4())
        try:
            evaluate_query_policy(
                tenant_id=identity.tenant_id,
                user_id=identity.user_id,
                role=identity.role,
                dataset_id=body.dataset_id,
                query_id=governance_query_id,
                parsed=parsed,
                effective_epsilon=effective_eps,
            )
        except PolicyViolationError as exc:
            app_metrics.QUERIES_TOTAL.labels(status="rejected").inc()
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    # ── Cache fast path ───────────────────────────────────────────────────────
    # Phase 3i: exact-match noisy-answer cache. A hit skips budget reserve /
    # DP execution entirely and returns the same noisy bytes — no resample,
    # no ε charge — as long as the entry is inside its TTL.
    if settings.query_cache_enabled:
        fingerprint = _cache_fingerprint(body, identity)
        hit = query_cache.get(
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            dataset_id=body.dataset_id,
            fingerprint=fingerprint,
        )
        if hit is not None:
            cached_env, expires_at = hit
            return await _finalize_cache_hit(cached_env, expires_at, body, identity)

        # Concurrency guard: NX-lock on the fingerprint so two concurrent
        # identical requests don't both run + both charge. Only meaningful
        # when Redis is live — without it we skip locking but still cache
        # the result. (The in-memory backend has no cross-process coordination
        # to offer, so the race is accepted; the ledger's per-query-id
        # reserve still prevents a single caller from being double-charged.)
        lock_token: str | None = None
        if redis_client.is_available():
            lock_token = await query_cache.acquire_query_lock(fingerprint)
            if lock_token is None:
                # Another caller holds the lock — poll for their answer.
                waited = await query_cache.wait_for_cache_entry(
                    tenant_id=identity.tenant_id,
                    user_id=identity.user_id,
                    dataset_id=body.dataset_id,
                    fingerprint=fingerprint,
                )
                if waited is not None:
                    cached_env, expires_at = waited
                    return await _finalize_cache_hit(
                        cached_env, expires_at, body, identity
                    )
                # Poll timed out (holder may have crashed). Run the pipeline
                # normally; skip caching because the other run likely will.
                return await _run_pipeline_and_finalize(body, identity)

        try:
            # Re-check cache after acquiring the lock: a tiny window exists
            # between the earlier GET and the SET-NX. Skipped on the no-lock
            # path — no other writer can have raced us in-process.
            if lock_token is not None:
                hit = query_cache.get(
                    tenant_id=identity.tenant_id,
                    user_id=identity.user_id,
                    dataset_id=body.dataset_id,
                    fingerprint=fingerprint,
                )
                if hit is not None:
                    cached_env, expires_at = hit
                    return await _finalize_cache_hit(
                        cached_env, expires_at, body, identity
                    )

            envelope = await _run_pipeline_and_finalize(body, identity)
            # Only a completed query reaches here — failures / rejections
            # raised HTTPException inside the pipeline.
            query_cache.put(
                tenant_id=identity.tenant_id,
                user_id=identity.user_id,
                dataset_id=body.dataset_id,
                fingerprint=fingerprint,
                envelope=envelope,
                epsilon_spent=envelope.privacy_accounting.epsilon_spent,
            )
            return envelope
        finally:
            if lock_token is not None:
                await query_cache.release_query_lock(fingerprint, lock_token)

    # Cache disabled entirely — run the pipeline with no cache side-effects.
    return await _run_pipeline_and_finalize(body, identity)


# ─── POST /v1/queries/simulate ────────────────────────────────────────────────


@router.post("/queries/simulate", response_model=QueryResultEnvelope)
async def simulate_query(
    body: QueryRequest,
    identity: Identity = Depends(require_query_access),
) -> QueryResultEnvelope:
    """Execute a simulation. Free on cache hit. Charges budget on cache miss."""
    from app.core.dp_engine.pipeline import _effective_epsilon

    if body.options.async_query:
        raise HTTPException(
            status_code=400,
            detail="Async simulation is not supported. Set async=false.",
        )

    effective_eps = _effective_epsilon(body.privacy.epsilon)
    fingerprint = _sim_fingerprint(
        identity.tenant_id, identity.user_id, body.dataset_id,
        body.query.sql, effective_eps,
    )

    # ── Cache hit ──────────────────────────────────────────────────────────────
    cached_env = await _sim_cache_get(fingerprint)
    if cached_env is not None:
        budget_snapshot = _build_budget_snapshot(identity.tenant_id, identity.user_id)
        sim_ext = SimulationExtension(
            simulation_id=fingerprint,
            epsilon_cost_preview=0.0,
            budget_remaining_after_preview=budget_snapshot.global_budget.remaining,
            from_simulation_cache=True,
            recommendation=None,
        )
        return QueryResultEnvelope(
            query_id=cached_env.query_id,
            status=cached_env.status,
            simulated=True,
            cached=True,
            cache_expires_at=None,
            result=cached_env.result,
            privacy_accounting=cached_env.privacy_accounting,
            budget=budget_snapshot,
            attack_flags=[],
            query_metadata=cached_env.query_metadata,
            simulation=sim_ext,
        )

    # ── Cache miss ─────────────────────────────────────────────────────────────
    try:
        query_id = str(uuid.uuid4())
        result = run_dp_query(
            body,
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            role=identity.role,
            query_id=query_id,
            simulated=True,
        )
    except BudgetExhaustedError as exc:
        app_metrics.QUERIES_TOTAL.labels(status="rejected").inc()
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except (QueryParseError, QueryValidationError) as exc:
        app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
        sentry_mod.capture_exception(exc)
        raise HTTPException(status_code=500, detail=f"Simulation failed: {exc}") from exc

    budget_snapshot = _build_budget_snapshot(identity.tenant_id, identity.user_id)
    sim_ext = SimulationExtension(
        simulation_id=fingerprint,
        # Simulation never charges budget — run_dp_query skips reserve/commit
        # when simulated=True, so epsilon_cost_preview is always 0.
        epsilon_cost_preview=0.0,
        budget_remaining_after_preview=budget_snapshot.global_budget.remaining,
        from_simulation_cache=False,
        recommendation=None,
    )

    final = QueryResultEnvelope(
        query_id=result.query_id,
        status=result.status,
        simulated=True,
        cached=False,
        cache_expires_at=None,
        result=result.result,
        privacy_accounting=result.privacy_accounting,
        budget=budget_snapshot,
        attack_flags=[],
        query_metadata=result.query_metadata,
        simulation=sim_ext,
    )

    await _sim_cache_put(fingerprint, final)
    # No budget update pushed — simulation is free, budget is unchanged.
    return final
