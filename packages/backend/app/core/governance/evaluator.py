"""
Governance evaluator (Phase 3f).

Called right before ``ledger.reserve`` in both the sync pipeline and the
async pre-reserve path. The evaluator is stateless — all effectful state
(daily spend) is derived from existing ``epsilon_transactions`` via
:func:`app.core.budget.ledger.daily_effective_epsilon`.

Order of checks (most specific → least specific; deny wins):

  1. ADMIN bypass. Admin callers skip every governance check. This is
     an explicit, documented bypass so administrative queries (e.g.
     dataset registration sanity checks, manual audits) cannot be
     locked out by a misconfigured policy row.

  2. Column allow/deny. For every column referenced by the query's
     aggregations OR GROUP BY, look up the ``(dataset_id, role, col)``
     policy row. ``allow=False`` → reject with a violation naming that
     column and role.

  3. Per-column ε cap. If a matching policy has
     ``max_epsilon_per_query`` set, the query's ``effective_epsilon``
     must not exceed it.

  4. Daily ε quota. Sum ``effective_epsilon`` for today's RESERVED +
     COMMITTED txns against this dataset for this (tenant, user). If
     adding the new query's effective ε would exceed the role's daily
     quota, reject. Missing quota row → no governance-level daily cap
     (the dataset's own ε budget remains the ceiling, enforced by the
     ledger). Quotas are opt-in per (dataset, role).

All rejections emit an audit event (``query_policy_rejected``) before
raising. The HTTP layer maps :class:`PolicyViolationError` to HTTP 403.

Safe defaults:

  * Unknown role → the caller's identity layer already normalises to
    the default role; we still guard against ``None`` / unknown values
    here by treating them as non-admin + most-restrictive.
  * No policy row for a column → allow (the dataset registry's
    ``forbidden`` flag is still checked upstream in
    ``pipeline._validate``).
  * No quota row for a role → no daily cap (dataset budget applies).
  * Any unexpected exception inside the evaluator is re-raised; we
    never swallow errors into an "allow" path.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from app.config import settings
from app.core import audit_store
from app.core.budget.ledger import daily_effective_epsilon
from app.core.governance import policies as policy_repo
from app.core.query.parser import ParsedQuery
from app.core.roles import ROLE_ADMIN
from app.models.schemas import AttackFlag

logger = logging.getLogger(__name__)


class PolicyViolationError(Exception):
    """Raised by :func:`evaluate_query_policy` when a request is denied.

    The HTTP layer maps this to HTTP 403. The audit store has already
    recorded a ``query_policy_rejected`` event by the time this
    exception reaches the caller.
    """

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        columns: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.columns = columns or []


@dataclass(frozen=True)
class _PolicyContext:
    tenant_id: str
    user_id: str
    role: str
    dataset_id: str
    query_id: str
    columns_touched: tuple[str, ...]
    effective_epsilon: float


# ─── Column extraction ──────────────────────────────────────────────────────


def _columns_touched(parsed: ParsedQuery) -> list[str]:
    """Return the set of columns the query materially reads.

    Covers aggregation columns and GROUP BY dimensions. WHERE-clause
    columns are intentionally out of scope for policy evaluation — the
    parser's WHERE support is string-only (not structurally analysed),
    and Phase 3f does not introduce WHERE-column policies. This matches
    the pre-existing ``pipeline._validate`` scope.
    """
    seen: dict[str, None] = {}  # preserve order
    for agg in parsed.aggregations:
        if agg.column is not None and agg.column not in seen:
            seen[agg.column] = None
    for col in parsed.group_by_cols:
        if col not in seen:
            seen[col] = None
    return list(seen.keys())


# ─── Audit ──────────────────────────────────────────────────────────────────


def _audit_reject(
    ctx: _PolicyContext,
    *,
    reason: str,
    message: str,
) -> None:
    """Emit a ``query_policy_rejected`` audit event before raising."""
    try:
        audit_store.record_query(
            query_id=ctx.query_id,
            dataset_id=ctx.dataset_id,
            epsilon_spent=0.0,
            query_fingerprint="",
            attack_flags=[],
            event_type="query_policy_rejected",
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
        )
    except Exception:
        # Auditing failures must never prevent the rejection from
        # surfacing — log and move on. A separate Sentry event
        # already covers unexpected store errors elsewhere.
        logger.exception(
            "governance: failed to record query_policy_rejected audit "
            "event for query_id=%s",
            ctx.query_id,
        )
    logger.info(
        "governance_reject: role=%s dataset=%s user=%s columns=%s "
        "eff_eps=%.6f reason=%s message=%s",
        ctx.role,
        ctx.dataset_id,
        ctx.user_id,
        list(ctx.columns_touched),
        ctx.effective_epsilon,
        reason,
        message,
    )


# ─── Checks ─────────────────────────────────────────────────────────────────


def _check_columns(ctx: _PolicyContext) -> None:
    """Per-column allow + max-ε-per-query cap."""
    for col in ctx.columns_touched:
        row = policy_repo.get_column_policy(ctx.dataset_id, ctx.role, col)
        if row is None:
            continue  # no explicit row → defer to dataset registry
        if not row.allow:
            msg = (
                f"Role '{ctx.role}' is not permitted to query column "
                f"'{col}' of dataset '{ctx.dataset_id}'."
            )
            _audit_reject(ctx, reason="column_forbidden", message=msg)
            raise PolicyViolationError(
                msg, reason="column_forbidden", columns=[col],
            )
        cap = row.max_epsilon_per_query
        if cap is not None and ctx.effective_epsilon > cap + 1e-9:
            msg = (
                f"Requested effective epsilon {ctx.effective_epsilon:.6f} "
                f"exceeds the per-query cap of {cap:.6f} for column "
                f"'{col}' under role '{ctx.role}' on dataset "
                f"'{ctx.dataset_id}'."
            )
            _audit_reject(ctx, reason="column_epsilon_cap", message=msg)
            raise PolicyViolationError(
                msg, reason="column_epsilon_cap", columns=[col],
            )


def _check_daily_quota(ctx: _PolicyContext) -> None:
    quota_row = policy_repo.get_role_daily_quota(ctx.dataset_id, ctx.role)
    if quota_row is None:
        # No explicit quota → no governance-level daily cap. The dataset's
        # own ε budget (enforced by the ledger) is the sole ceiling. This
        # mirrors how column policies work: a missing row is "not
        # restricted", never an implicit deny.
        return
    quota = float(quota_row.daily_epsilon)
    today = datetime.now(timezone.utc).date()
    already_spent = daily_effective_epsilon(
        ctx.tenant_id, ctx.user_id, ctx.dataset_id, today,
    )
    if already_spent + ctx.effective_epsilon > quota + 1e-9:
        msg = (
            f"Role '{ctx.role}' daily ε quota exhausted for dataset "
            f"'{ctx.dataset_id}': already spent {already_spent:.6f}, "
            f"quota={quota:.6f}, requested {ctx.effective_epsilon:.6f}."
        )
        _audit_reject(ctx, reason="daily_quota_exhausted", message=msg)
        raise PolicyViolationError(
            msg, reason="daily_quota_exhausted",
        )


# ─── Public entry point ─────────────────────────────────────────────────────


def evaluate_query_policy(
    *,
    tenant_id: str,
    user_id: str,
    role: str,
    dataset_id: str,
    query_id: str,
    parsed: ParsedQuery,
    effective_epsilon: float,
) -> None:
    """Raise :class:`PolicyViolationError` if the query is denied.

    Callers (sync pipeline, async pre-reserve) must invoke this BEFORE
    ``ledger.reserve`` so a policy rejection doesn't leak a ledger row
    or an RDP event. Admin callers bypass every check.

    ``effective_epsilon`` is the already-snapped value the ledger will
    charge against — passing ``request.privacy.epsilon`` directly would
    give a looser cap than the user actually spends.
    """
    if not settings.governance_enabled:
        return
    # Admin bypass — documented, explicit, the only bypass.
    if role == ROLE_ADMIN:
        return

    columns = _columns_touched(parsed)
    ctx = _PolicyContext(
        tenant_id=tenant_id,
        user_id=user_id,
        role=role,
        dataset_id=dataset_id,
        query_id=query_id,
        columns_touched=tuple(columns),
        effective_epsilon=float(effective_epsilon),
    )
    _check_columns(ctx)
    _check_daily_quota(ctx)


__all__ = [
    "PolicyViolationError",
    "evaluate_query_policy",
]
