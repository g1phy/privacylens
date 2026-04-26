"""
Authoritative privacy accountant — Phase 3c cutover.

This module picks which privacy-accounting strategy is the source of
truth for budget enforcement: sequential composition (legacy) or RDP
(Rényi-DP) composition. The choice is driven by
``settings.accountant_mode``:

    sequential   — charge = effective_epsilon (basic composition).
                   Zero RDP work done. This is the legacy behavior and
                   the default for a drop-in upgrade.
    shadow       — charge = effective_epsilon (same as sequential). RDP
                   is logged alongside via :mod:`shadow_accountant` so
                   operators can compare the two before flipping to
                   ``rdp`` mode. Identical charging to ``sequential``.
    rdp          — charge = RDP(total_events ∪ new_events) - RDP(total_events).
                   The ledger sees the RDP-composition delta, not the
                   raw effective_epsilon. Budget exhaustion is therefore
                   decided under the RDP curve. **Fails closed** — a
                   failure inside RDP computation in this mode raises
                   :class:`AuthoritativeAccountantError` and the caller
                   rejects the query. No silent fallback.

Persistence contract
====================
The caller (``pipeline.run_dp_query``) is responsible for:
  * Calling :func:`decide_charge` BEFORE ``ledger.reserve`` to obtain the
    per-query charge + an :class:`AccountantDecision` for logging /
    persistence.
  * Calling :func:`commit_events` AFTER ``ledger.commit`` so the
    authoritative accountant's running history advances only for
    queries that actually succeeded.
  * Calling :func:`rollback_events` AFTER ``ledger.rollback`` so pending
    reservations are discarded symmetrically.

In-memory history
=================
For mode=rdp the history of Laplace events per
``(tenant, user, dataset)`` scope is kept in a module-level dict so
composition is O(N) in the number of queries committed for that scope.
On process restart this resets — matching the pattern used by the
shadow accountant and the ``_MemoryBackend`` ledger. For production the
``epsilon_transactions`` table is the system of record; a future phase
can rebuild the in-memory state at startup from the persisted
``mechanism_type`` / ``effective_epsilon`` columns.

The shadow accountant's module-level state is NOT reused: shadow state
is diagnostic and may be disabled independently. We keep them separate
so tests can pin behavior of each.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Literal, Optional, Tuple

from app.config import settings
from app.core.budget import shadow_accountant

logger = logging.getLogger("app.dp.accountant")


AccountantMode = Literal["sequential", "shadow", "rdp"]

# The mechanism type reported on the decision payload. "laplace" for
# pure-Laplace queries (legacy default); "gaussian" when the request
# opts into (ε, δ)-DP via Gaussian; "exponential" for quantile / median
# queries (pure ε-DP, composed via a Laplace upper bound — see
# shadow_accountant._compose_rdp_epsilon). Mixed queries (Exponential
# aggregation + Laplace suppression event) still report the
# aggregation-level choice.
MechanismType = Literal["laplace", "gaussian", "exponential"]


class AuthoritativeAccountantError(RuntimeError):
    """Raised when the authoritative accountant cannot produce a charge
    under the current mode.

    In ``mode=rdp`` this must bubble up to the API layer and be mapped to
    a 5xx response. There is NO silent fallback to sequential — the
    cutover brief requires fail-closed semantics.
    """


# ─── Decision payload ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class AccountantDecision:
    """The authoritative accountant's verdict for one query.

    * ``charge_epsilon`` is the amount debited from the ledger.
      Under sequential/shadow this equals ``effective_epsilon``; under
      rdp it is the RDP-composition delta.
    * ``authoritative_epsilon`` is the absolute cumulative ε attributed
      to this query under the selected mode (useful for audit logs).
    * ``sequential_epsilon`` / ``rdp_epsilon`` are the *per-query*
      figures under each accountant, filled on a best-effort basis —
      ``rdp_epsilon`` may be ``None`` in mode=sequential since we skip
      the RDP computation entirely.
    """

    mode: AccountantMode
    mechanism_type: MechanismType
    charge_epsilon: float
    sequential_epsilon: float
    rdp_epsilon: Optional[float]
    delta_spent: float
    target_delta: float
    authoritative_epsilon: float
    n_events: int


# ─── Pending / committed event tracking ──────────────────────────────────────


@dataclass
class _ScopeState:
    committed: List[shadow_accountant.MechanismEvent] = field(default_factory=list)
    # Pending events indexed by query_id so rollback can discard without
    # polluting the committed history. Each value is the event list that
    # was "reserved" for that query.
    pending: Dict[str, List[shadow_accountant.MechanismEvent]] = field(default_factory=dict)
    # Cumulative charge under the authoritative accountant (needed
    # because under mode=rdp the per-query charge is a delta; summing
    # deltas here lets ``get_authoritative_total`` answer in O(1)).
    total_charge: float = 0.0
    # Phase 3-stab C3: cache the AccountantDecision keyed by query_id so
    # a retry with the same ``query_id`` returns EXACTLY the same
    # decision (same charge, same rdp_epsilon, same delta_spent) rather
    # than re-composing RDP and possibly diverging when unrelated
    # queries committed between the first and second call. Cleared on
    # commit / rollback — once the query is finalised a new query_id
    # would be needed to retry anyway.
    pending_decisions: Dict[str, "AccountantDecision"] = field(default_factory=dict)


_lock = threading.Lock()
_state: Dict[Tuple[str, str, str], _ScopeState] = {}


def _scope_key(tenant_id: str, user_id: str, dataset_id: str) -> Tuple[str, str, str]:
    return (tenant_id, user_id, dataset_id)


def _get_scope(tenant_id: str, user_id: str, dataset_id: str) -> _ScopeState:
    k = _scope_key(tenant_id, user_id, dataset_id)
    if k not in _state:
        _state[k] = _ScopeState()
    return _state[k]


def reset_for_testing() -> None:
    """Wipe in-memory state. Called by the autouse test fixture."""
    with _lock:
        _state.clear()


# ─── Decision entry point ────────────────────────────────────────────────────


def decide_charge(
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    query_id: str,
    effective_epsilon: float,
    events: List[shadow_accountant.MechanismEvent],
    mechanism_type: MechanismType = "laplace",
    delta: float = 0.0,
) -> AccountantDecision:
    """Compute the ledger charge for one query under the current mode.

    Side-effect: the ``events`` list is stashed as *pending* under
    ``query_id`` so a subsequent :func:`commit_events` or
    :func:`rollback_events` can act on it. Re-issuing ``decide_charge``
    for the same ``query_id`` (idempotent retry) returns the CACHED
    decision — both the charge and the RDP numbers — so a retry never
    diverges from the first decision even when unrelated queries
    committed to this scope in between (Phase 3-stab C3).

    Raises:
        AuthoritativeAccountantError: mode=rdp and RDP composition
            failed for any reason. The caller MUST reject the query —
            there is no silent fallback to sequential.
    """
    # Phase 3-stab C3: idempotent retry short-circuit. Check BEFORE doing
    # any RDP work so retries are cheap.
    with _lock:
        cached_scope = _state.get(_scope_key(tenant_id, user_id, dataset_id))
        if cached_scope is not None:
            cached_decision = cached_scope.pending_decisions.get(query_id)
            if cached_decision is not None:
                return cached_decision

    mode: AccountantMode = settings.accountant_mode
    target_delta = float(settings.rdp_shadow_target_delta)

    # Sequential side — always computable in constant time; no library
    # dependency, no exception surface.
    sequential_epsilon = float(effective_epsilon)

    rdp_epsilon: Optional[float] = None
    charge_epsilon: float = sequential_epsilon
    authoritative_epsilon: float = sequential_epsilon

    with _lock:
        scope = _get_scope(tenant_id, user_id, dataset_id)

        if mode == "rdp":
            if not shadow_accountant._LIB_AVAILABLE:
                # Mode=rdp requires the library. Fail closed.
                raise AuthoritativeAccountantError(
                    "accountant_mode=rdp but dp_accounting library is unavailable: "
                    f"{shadow_accountant._LIB_IMPORT_ERROR}"
                )
            try:
                # Compose the history *without* this query's events so
                # we can measure the delta, then with them.
                prior_rdp = (
                    shadow_accountant._compose_rdp_epsilon(scope.committed, target_delta)
                    if scope.committed
                    else 0.0
                )
                proposed_rdp = shadow_accountant._compose_rdp_epsilon(
                    scope.committed + list(events), target_delta
                )
            except Exception as exc:
                # Fail closed — the caller will reject the query.
                raise AuthoritativeAccountantError(
                    f"RDP composition failed for query_id={query_id!r}: {exc}"
                ) from exc

            delta_rdp = max(0.0, float(proposed_rdp) - float(prior_rdp))
            # Per-query RDP "cost": the marginal contribution of this
            # query to the cumulative ε. That's the charge under rdp.
            rdp_epsilon = delta_rdp
            charge_epsilon = delta_rdp
            authoritative_epsilon = float(proposed_rdp)
        elif mode == "shadow":
            # Shadow mode charges sequentially but we can compute RDP for
            # the decision log (separate from the shadow_accountant's
            # own state — that runs independently in the pipeline).
            if shadow_accountant._LIB_AVAILABLE:
                try:
                    rdp_epsilon = float(
                        shadow_accountant._compose_rdp_epsilon(list(events), target_delta)
                    )
                except Exception:
                    # Shadow is diagnostic — swallow; keep charging
                    # sequentially so the query still runs.
                    rdp_epsilon = None

        # Under mode=rdp, the composition is w.r.t. target_delta regardless
        # of per-event δ — that's the whole point of the RDP→(ε,δ)
        # conversion. Under sequential/shadow, the δ spent is what the
        # caller declared for this query (0 for pure-Laplace, >0 for
        # Gaussian).
        if mode == "rdp":
            delta_spent = target_delta
        else:
            delta_spent = float(delta) if mechanism_type == "gaussian" else 0.0

        decision = AccountantDecision(
            mode=mode,
            mechanism_type=mechanism_type,
            charge_epsilon=float(charge_epsilon),
            sequential_epsilon=float(sequential_epsilon),
            rdp_epsilon=rdp_epsilon,
            delta_spent=delta_spent,
            target_delta=target_delta,
            authoritative_epsilon=float(authoritative_epsilon),
            n_events=len(events),
        )

        # Stash events + decision as pending — commit/rollback will finalise.
        # Store both under the lock so a concurrent retry can't observe an
        # intermediate state (events-set, decision-unset).
        scope.pending[query_id] = list(events)
        scope.pending_decisions[query_id] = decision

    return decision


def commit_events(
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    query_id: str,
    charge_epsilon: float,
) -> None:
    """Advance the authoritative history for a successfully committed query.

    Idempotent — calling commit twice for the same ``query_id`` is a
    no-op, matching the ledger contract.
    """
    with _lock:
        scope = _get_scope(tenant_id, user_id, dataset_id)
        events = scope.pending.pop(query_id, None)
        # Phase 3-stab C3: drop the cached decision too — once committed
        # a retry under this query_id isn't allowed anyway.
        scope.pending_decisions.pop(query_id, None)
        if events is None:
            return  # no pending or already committed
        scope.committed.extend(events)
        scope.total_charge += float(charge_epsilon)


def rollback_events(
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    query_id: str,
) -> None:
    """Discard pending events for a query that was not committed.

    Idempotent. Does not touch ``committed`` / ``total_charge``.
    """
    with _lock:
        scope = _get_scope(tenant_id, user_id, dataset_id)
        scope.pending.pop(query_id, None)
        # Phase 3-stab C3: drop the cached decision so a subsequent
        # ``decide_charge`` with the same query_id gets a fresh
        # computation (the reservation was rolled back — any retry is a
        # new query lifecycle).
        scope.pending_decisions.pop(query_id, None)


# ─── Introspection helpers ──────────────────────────────────────────────────


def get_state_for_testing(
    tenant_id: str, user_id: str, dataset_id: str
) -> Tuple[int, int, float]:
    """Return (n_committed_events, n_pending_queries, total_charge). Tests only."""
    with _lock:
        scope = _get_scope(tenant_id, user_id, dataset_id)
        return (len(scope.committed), len(scope.pending), float(scope.total_charge))


# ─── Structured logging ─────────────────────────────────────────────────────


def log_decision(
    decision: AccountantDecision,
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    query_id: str,
    request_id: Optional[str],
    requested_epsilon: float,
    effective_epsilon: float,
) -> None:
    """Emit one structured log line per accountant decision.

    Event name is ``accountant_decision`` so log aggregators can keep
    this stream distinct from the ``dp_accounting_shadow`` stream
    emitted by Phase 3b.
    """
    payload = {
        "event": "accountant_decision",
        "accountant_mode": decision.mode,
        "mechanism_type": decision.mechanism_type,
        "query_id": query_id,
        "request_id": request_id,
        "tenant_id": tenant_id,
        "user_id": user_id,
        "dataset_id": dataset_id,
        "requested_epsilon": float(requested_epsilon),
        "effective_epsilon": float(effective_epsilon),
        "sequential_epsilon": decision.sequential_epsilon,
        "rdp_epsilon": decision.rdp_epsilon,
        "charge_epsilon": decision.charge_epsilon,
        "authoritative_epsilon": decision.authoritative_epsilon,
        "delta_spent": decision.delta_spent,
        "target_delta": decision.target_delta,
        "n_events": decision.n_events,
    }
    logger.info(
        "accountant_decision mode=%s query_id=%s request_id=%s "
        "seq_eps=%s rdp_eps=%s charge=%s auth_eps=%s n_events=%d",
        decision.mode,
        query_id,
        request_id,
        decision.sequential_epsilon,
        decision.rdp_epsilon,
        decision.charge_epsilon,
        decision.authoritative_epsilon,
        decision.n_events,
        extra=payload,
    )
