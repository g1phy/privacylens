"""
Shadow (RDP) privacy accountant — Phase 3b.

This module runs **in parallel** with the sequential accountant in
:mod:`app.core.budget.accountant` / :mod:`app.core.budget.ledger`. It does
not charge, reserve, or enforce budget. Its single job is to compute a
Rényi-DP (RDP) estimate of the privacy cost of the same queries the
sequential accountant charges, and emit a structured log line per query
so operators can compare the two accountants before we consider
promoting RDP to the authoritative source.

Hard guarantees the pipeline relies on:

* Every public entry point is wrapped in a broad ``try / except`` —
  an RDP computation blowing up MUST NOT affect budget enforcement,
  query acceptance/rejection, or API responses.
* When ``settings.enable_rdp_shadow`` is False the module is a no-op.
* Simulated queries are skipped (the sequential side of that flow also
  does not charge budget — see ``pipeline.run_dp_query``'s ``simulated``
  branch).

Cumulative per-``(tenant_id, user_id, dataset_id)`` state is kept in
memory. On process restart it resets, which is fine — shadow numbers are
diagnostic and do not need to survive restarts. For tests, call
:func:`reset_for_testing` or use the autouse fixture in ``conftest.py``.

We use Google's ``dp-accounting`` library (``dp_accounting.rdp.RdpAccountant``).
If the library is ever uninstalled at runtime, the import is guarded so
the module still loads — every entry point degrades to a warning log,
the query flow is unaffected.
"""
from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass
from typing import List, Optional, Tuple

from app.config import settings

logger = logging.getLogger("app.dp.shadow")


# ─── Library import (guarded) ────────────────────────────────────────────────

try:
    from dp_accounting import dp_event, rdp  # type: ignore

    _LIB_AVAILABLE = True
    _LIB_IMPORT_ERROR: Optional[str] = None
except Exception as exc:  # pragma: no cover — only fires if lib missing
    dp_event = None  # type: ignore[assignment]
    rdp = None  # type: ignore[assignment]
    _LIB_AVAILABLE = False
    _LIB_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"


# ─── Event structures ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class MechanismEvent:
    """A single DP mechanism invocation — the input the shadow accountant
    consumes. One Laplace / Gaussian aggregation → one event; the noisy
    suppression threshold is another event (always Laplace).

    Attributes:
        mechanism: ``"laplace"`` or ``"gaussian"``. Gaussian requires a
            positive ``delta``.
        sensitivity: Sensitivity Δ of the query (L1 for Laplace, L2 for
            Gaussian — same numeric value in the scalar-aggregation case).
        epsilon: The per-event privacy parameter.
        delta: The per-event δ target for Gaussian. None for Laplace.
    """

    mechanism: str
    sensitivity: float
    epsilon: float
    delta: Optional[float] = None


@dataclass(frozen=True)
class ShadowResult:
    """Outcome of running the shadow accountant for a single query.

    All fields are floats; ``rdp_epsilon`` may be ``math.inf`` if the
    evaluated RDP curve does not dominate the target δ for any tracked
    order. We log the value and keep going — the sequential accountant
    is the authoritative guard, so even an infinite shadow estimate
    cannot reject a query.
    """

    sequential_epsilon: float
    rdp_epsilon: float
    delta: float  # sequential - rdp (positive = RDP is tighter)
    cumulative_sequential_epsilon: float
    cumulative_rdp_epsilon: float
    target_delta: float


# ─── State ───────────────────────────────────────────────────────────────────
# Per-(tenant, user, dataset) list of events seen so far. The cumulative
# RDP epsilon is recomputed from the full list on every query. That's
# O(N) per query where N is queries-so-far; for a shadow diagnostic this
# is fine (sequential is the hot path).


_lock = threading.Lock()
_events_by_scope: dict[Tuple[str, str, str], List[MechanismEvent]] = {}
_sequential_total: dict[Tuple[str, str, str], float] = {}


def _scope_key(tenant_id: str, user_id: str, dataset_id: str) -> Tuple[str, str, str]:
    return (tenant_id, user_id, dataset_id)


def reset_for_testing() -> None:
    """Wipe in-memory shadow state. Called by the autouse test fixture."""
    with _lock:
        _events_by_scope.clear()
        _sequential_total.clear()


# ─── RDP computation ─────────────────────────────────────────────────────────


def _compose_rdp_epsilon(
    events: List[MechanismEvent], target_delta: float
) -> float:
    """Compose a list of ``MechanismEvent`` through an RDP accountant and
    return the (ε, target_delta) point.

    Uses ``dp_accounting.rdp.RdpAccountant`` with its default set of RDP
    orders. For a Laplace mechanism with sensitivity Δ and ε the
    equivalent ``noise_multiplier`` (per dp-accounting's convention of
    L1 sensitivity 1) is ``Δ / ε / Δ == 1 / ε`` — the mechanism is
    scale-invariant in Δ when sensitivity is also rescaled.
    """
    if not _LIB_AVAILABLE:  # pragma: no cover — guarded by caller
        raise RuntimeError(f"dp_accounting not available: {_LIB_IMPORT_ERROR}")

    accountant = rdp.RdpAccountant()
    for ev in events:
        if ev.epsilon <= 0:
            raise ValueError(f"Non-positive epsilon in shadow event: {ev.epsilon}")
        if ev.mechanism == "laplace":
            # noise_multiplier = noise_scale / sensitivity = (Δ/ε) / Δ = 1/ε.
            accountant.compose(
                dp_event.LaplaceDpEvent(noise_multiplier=1.0 / ev.epsilon)
            )
        elif ev.mechanism == "gaussian":
            if ev.delta is None or not (0.0 < ev.delta < 1.0):
                raise ValueError(
                    f"Gaussian event requires delta in (0, 1), got {ev.delta!r}"
                )
            # σ = Δ · sqrt(2·ln(1.25/δ)) / ε, so noise_multiplier = σ/Δ.
            noise_multiplier = math.sqrt(2.0 * math.log(1.25 / ev.delta)) / ev.epsilon
            accountant.compose(
                dp_event.GaussianDpEvent(noise_multiplier=noise_multiplier)
            )
        elif ev.mechanism == "exponential":
            # Exponential mechanism is (ε, 0)-DP. dp_accounting does not
            # expose a dedicated "pure ε-DP" RDP event, but Laplace
            # (noise_multiplier = 1/ε) is a valid upper bound — its RDP
            # curve dominates any pure-ε-DP mechanism at every order α.
            # So composing the exponential event as LaplaceDpEvent(1/ε)
            # is SOUND (conservative): the authoritative ε(δ) we report
            # is ≥ the true ε(δ) of the exponential mechanism. See
            # Mironov, Rényi Differential Privacy (2017), §3, for the
            # pure-DP → RDP bound.
            accountant.compose(
                dp_event.LaplaceDpEvent(noise_multiplier=1.0 / ev.epsilon)
            )
        else:
            raise ValueError(f"Unsupported mechanism for shadow: {ev.mechanism!r}")
    return float(accountant.get_epsilon(target_delta=target_delta))


# ─── Public entry point ──────────────────────────────────────────────────────


def record_query(
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    query_id: str,
    request_id: Optional[str],
    requested_epsilon: float,
    effective_epsilon: float,
    mechanism_events: List[MechanismEvent],
    simulated: bool,
) -> Optional[ShadowResult]:
    """Record one query in the shadow accountant and emit a structured log.

    Returns the computed :class:`ShadowResult` on success, or ``None`` if
    shadow accounting is disabled, the library is unavailable, or an
    internal error is swallowed. The caller MUST NOT depend on the
    return value for correctness — it exists only for tests.
    """
    if not settings.enable_rdp_shadow:
        return None
    if simulated:
        # Simulated queries don't charge budget on the sequential side;
        # accounting them in the shadow would inflate the cumulative.
        return None
    if not _LIB_AVAILABLE:
        logger.warning(
            "RDP shadow accounting disabled — dp_accounting import failed: %s",
            _LIB_IMPORT_ERROR,
        )
        return None
    if not mechanism_events:
        return None

    try:
        target_delta = float(settings.rdp_shadow_target_delta)
        key = _scope_key(tenant_id, user_id, dataset_id)

        with _lock:
            _events_by_scope.setdefault(key, []).extend(mechanism_events)
            _sequential_total[key] = (
                _sequential_total.get(key, 0.0) + effective_epsilon
            )
            scope_events = list(_events_by_scope[key])
            cumulative_sequential = _sequential_total[key]

        # Compose both cumulative and this-query-only epsilons.
        rdp_cumulative = _compose_rdp_epsilon(scope_events, target_delta)
        rdp_this_query = _compose_rdp_epsilon(
            list(mechanism_events), target_delta
        )

        result = ShadowResult(
            sequential_epsilon=float(effective_epsilon),
            rdp_epsilon=float(rdp_this_query),
            delta=float(effective_epsilon) - float(rdp_this_query),
            cumulative_sequential_epsilon=float(cumulative_sequential),
            cumulative_rdp_epsilon=float(rdp_cumulative),
            target_delta=target_delta,
        )

        logger.info(
            "dp_accounting_shadow query_id=%s request_id=%s user_id=%s "
            "tenant_id=%s dataset_id=%s requested_eps=%s effective_eps=%s "
            "sequential_eps=%s rdp_eps=%s delta=%s cum_seq=%s cum_rdp=%s "
            "target_delta=%s n_events=%d",
            query_id,
            request_id,
            user_id,
            tenant_id,
            dataset_id,
            requested_epsilon,
            effective_epsilon,
            result.sequential_epsilon,
            result.rdp_epsilon,
            result.delta,
            result.cumulative_sequential_epsilon,
            result.cumulative_rdp_epsilon,
            result.target_delta,
            len(mechanism_events),
            extra={
                "event": "dp_accounting_shadow",
                "query_id": query_id,
                "request_id": request_id,
                "user_id": user_id,
                "tenant_id": tenant_id,
                "dataset_id": dataset_id,
                "requested_epsilon": requested_epsilon,
                "effective_epsilon": effective_epsilon,
                "sequential_epsilon": result.sequential_epsilon,
                "rdp_epsilon": result.rdp_epsilon,
                "delta": result.delta,
                "cumulative_sequential_epsilon": result.cumulative_sequential_epsilon,
                "cumulative_rdp_epsilon": result.cumulative_rdp_epsilon,
                "target_delta": result.target_delta,
                "n_events": len(mechanism_events),
            },
        )
        return result

    except Exception as exc:
        # Broad catch is deliberate. Shadow accounting is diagnostic;
        # it must never take a query down. Log it and move on.
        logger.warning(
            "RDP shadow accounting failed for query_id=%s: %s",
            query_id,
            exc,
            exc_info=True,
        )
        return None


def get_cumulative_for_testing(
    tenant_id: str, user_id: str, dataset_id: str
) -> Tuple[float, int]:
    """Return (sequential_total, n_events) for a scope. Test helper only."""
    key = _scope_key(tenant_id, user_id, dataset_id)
    with _lock:
        return (
            _sequential_total.get(key, 0.0),
            len(_events_by_scope.get(key, [])),
        )
