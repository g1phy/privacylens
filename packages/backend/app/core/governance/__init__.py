"""
Role-based privacy policies / governance (Phase 3f).

This package enforces pre-reservation checks that are orthogonal to
ε-budget arithmetic:

  * Per-role, per-column allow/deny — ADMIN always allowed; ANALYST /
    AUDITOR restricted per policy row.
  * Per-column max effective ε in a single query.
  * Per-role daily ε cap (sum of effective_epsilon across today's UTC
    RESERVED + COMMITTED epsilon_transactions against the dataset).

Enforcement runs BEFORE ``ledger.reserve`` in both the sync pipeline
(app.core.dp_engine.pipeline.run_dp_query) and the async pre-reserve
path (app.api.queries._execute_async). Violations raise
:class:`PolicyViolationError` which the HTTP layer maps to 403.

The package exposes three public entry points:

  * :func:`evaluate_query_policy` — the single call site used by the
    pipeline.
  * :func:`reset_for_testing` — wipe the in-memory policy store
    between tests.
  * :mod:`policies` (the policy repository) for the admin CLI.
"""
from __future__ import annotations

from app.core.governance.evaluator import (
    PolicyViolationError,
    evaluate_query_policy,
)
from app.core.governance.policies import (
    ColumnPolicySpec,
    RoleDailyQuotaSpec,
    delete_column_policy,
    delete_role_daily_quota,
    list_column_policies,
    list_role_daily_quotas,
    reset_for_testing,
    upsert_column_policy,
    upsert_role_daily_quota,
)

__all__ = [
    "ColumnPolicySpec",
    "PolicyViolationError",
    "RoleDailyQuotaSpec",
    "delete_column_policy",
    "delete_role_daily_quota",
    "evaluate_query_policy",
    "list_column_policies",
    "list_role_daily_quotas",
    "reset_for_testing",
    "upsert_column_policy",
    "upsert_role_daily_quota",
]
