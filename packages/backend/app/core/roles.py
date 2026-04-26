"""
Role constants and role-group aliases for RBAC (Phase 2.12).

Three roles, assigned per-user in the ``users`` table:

  ADMIN    — register datasets, perform administrative dataset actions.
             Inherits every permission the other two roles have (by
             being listed in every role-group below).
  ANALYST  — run queries, simulate, preview cohorts, view own budget
             and own audit history.
  AUDITOR  — read audit / query history only. **Must not** run
             analytical queries.

The groups below are the *only* values that should be passed to
``require_roles(...)`` at endpoint declaration sites — keeping them
named makes the policy visible in one place instead of scattered
across routers.
"""
from __future__ import annotations

ROLE_ADMIN = "ADMIN"
ROLE_ANALYST = "ANALYST"
ROLE_AUDITOR = "AUDITOR"

VALID_ROLES: frozenset[str] = frozenset({ROLE_ADMIN, ROLE_ANALYST, ROLE_AUDITOR})

# ── Role groups used by endpoint guards ─────────────────────────────────────
# Every authenticated user — dataset catalog is public inside the platform.
ALL_ROLES: frozenset[str] = VALID_ROLES

# Can run/simulate queries and consume ε-budget.
QUERY_ROLES: frozenset[str] = frozenset({ROLE_ADMIN, ROLE_ANALYST})

# Can read audit / query history. Analysts see only their own history
# today — the endpoint scopes by (tenant, user) regardless of role —
# so letting them view it preserves existing UX without weakening the
# auditor's read access.
AUDIT_READ_ROLES: frozenset[str] = frozenset({ROLE_ADMIN, ROLE_ANALYST, ROLE_AUDITOR})

# Budget state is operational, not audit. Auditors don't need it;
# analysts need their own view; admins need the full view.
BUDGET_ROLES: frozenset[str] = frozenset({ROLE_ADMIN, ROLE_ANALYST})

# Administrative dataset actions (currently only exposed via the CLI
# ``scripts/register_dataset``; kept here so any future HTTP admin
# endpoint gates against the same set).
ADMIN_ROLES: frozenset[str] = frozenset({ROLE_ADMIN})
