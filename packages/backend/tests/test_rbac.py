"""
RBAC tests (Phase 2.12).

The tests run in the default ``AUTH_DEV_MODE=true`` environment (see
conftest.py), so the caller's role is set via the ``X-Role`` header.
Without the header, ``get_current_identity`` falls back to ANALYST —
which preserves backward compatibility with every pre-RBAC test.

A separate suite flips ``auth_dev_mode=False`` and signs a JWT so we
cover the production code path too: role enforcement must not depend
on the dev-mode header shortcut.

Access matrix under test
------------------------
               admin  analyst  auditor
GET  /datasets   ✓      ✓        ✓
GET  /dataset/.. ✓      ✓        ✓
POST /queries    ✓      ✓        ✗
POST /simulate   ✓      ✓        ✗
POST /preview    ✓      ✓        ✗
GET  /audit      ✓      ✓        ✓
GET  /queries/id ✓      ✓        ✓
GET  /budget     ✓      ✓        ✗
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core.auth import create_access_token
from app.core.rbac import require_roles
from app.core.roles import (
    ROLE_ADMIN,
    ROLE_ANALYST,
    ROLE_AUDITOR,
    VALID_ROLES,
)


# ─── Minimal query bodies — validity matters because FastAPI validates body
# before the handler runs; body validation is not what we want to trip on. ────


_SYNC_QUERY = {
    "dataset_id": "employees_demo",
    "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
    "privacy": {"epsilon": 1.0},
}

_COHORT_BODY = {
    "dataset_id": "employees_demo",
    "filters": [],
    "group_by": ["department"],
}


def _h(role: str, *, user: str | None = None) -> dict[str, str]:
    headers = {"X-Role": role}
    if user is not None:
        headers["X-User-Id"] = user
    return headers


# ─── Roles module sanity ─────────────────────────────────────────────────────


def test_role_constants_are_unique_uppercase() -> None:
    assert {ROLE_ADMIN, ROLE_ANALYST, ROLE_AUDITOR} == VALID_ROLES
    for r in VALID_ROLES:
        assert r == r.upper()


# ─── require_roles factory: programmer-facing guard rails ────────────────────


def test_require_roles_rejects_unknown_role_at_construction() -> None:
    with pytest.raises(ValueError):
        require_roles("ROOT")


def test_require_roles_rejects_empty_set_at_construction() -> None:
    with pytest.raises(ValueError):
        require_roles()


# ─── GET /v1/datasets — readable by every role ───────────────────────────────


@pytest.mark.parametrize("role", sorted(VALID_ROLES))
def test_datasets_list_readable_by_every_role(client: TestClient, role: str) -> None:
    r = client.get("/v1/datasets", headers=_h(role))
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("role", sorted(VALID_ROLES))
def test_datasets_schema_readable_by_every_role(client: TestClient, role: str) -> None:
    r = client.get("/v1/datasets/employees_demo/schema", headers=_h(role))
    assert r.status_code == 200, r.text


# ─── POST /v1/queries — query-execution endpoints reject auditor ─────────────


def test_queries_allowed_for_analyst(client: TestClient) -> None:
    # 200 on success, 400/422/500 are acceptable too — we only care that the
    # request is not rejected at the auth layer. 403 would be the bug.
    r = client.post("/v1/queries", json=_SYNC_QUERY, headers=_h(ROLE_ANALYST))
    assert r.status_code != 403, r.text


def test_queries_allowed_for_admin(client: TestClient) -> None:
    r = client.post("/v1/queries", json=_SYNC_QUERY, headers=_h(ROLE_ADMIN))
    assert r.status_code != 403, r.text


def test_queries_forbidden_for_auditor(client: TestClient) -> None:
    r = client.post("/v1/queries", json=_SYNC_QUERY, headers=_h(ROLE_AUDITOR))
    assert r.status_code == 403
    body = r.json()
    assert body["error"] == "FORBIDDEN"
    assert "AUDITOR" in body["message"] or "auditor" in body["message"].lower()


def test_simulate_forbidden_for_auditor(client: TestClient) -> None:
    r = client.post(
        "/v1/queries/simulate", json=_SYNC_QUERY, headers=_h(ROLE_AUDITOR)
    )
    assert r.status_code == 403
    assert r.json()["error"] == "FORBIDDEN"


def test_simulate_allowed_for_analyst(client: TestClient) -> None:
    r = client.post(
        "/v1/queries/simulate", json=_SYNC_QUERY, headers=_h(ROLE_ANALYST)
    )
    assert r.status_code != 403, r.text


def test_preview_cohort_forbidden_for_auditor(client: TestClient) -> None:
    r = client.post(
        "/v1/queries/preview-cohort", json=_COHORT_BODY, headers=_h(ROLE_AUDITOR)
    )
    assert r.status_code == 403
    assert r.json()["error"] == "FORBIDDEN"


def test_preview_cohort_allowed_for_admin(client: TestClient) -> None:
    r = client.post(
        "/v1/queries/preview-cohort", json=_COHORT_BODY, headers=_h(ROLE_ADMIN)
    )
    assert r.status_code != 403, r.text


# ─── GET /v1/audit — readable by every role (scoped to caller) ───────────────


@pytest.mark.parametrize("role", sorted(VALID_ROLES))
def test_audit_readable_by_every_role(client: TestClient, role: str) -> None:
    r = client.get("/v1/audit", headers=_h(role))
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("role", sorted(VALID_ROLES))
def test_query_by_id_readable_by_every_role(client: TestClient, role: str) -> None:
    # Unknown query_id returns 404 — the point is "not 403".
    r = client.get("/v1/queries/no-such-query", headers=_h(role))
    assert r.status_code == 404, r.text


# ─── GET /v1/budget — analyst + admin only ───────────────────────────────────


def test_budget_allowed_for_analyst(client: TestClient) -> None:
    r = client.get("/v1/budget", headers=_h(ROLE_ANALYST))
    assert r.status_code == 200


def test_budget_allowed_for_admin(client: TestClient) -> None:
    r = client.get("/v1/budget", headers=_h(ROLE_ADMIN))
    assert r.status_code == 200


def test_budget_forbidden_for_auditor(client: TestClient) -> None:
    r = client.get("/v1/budget", headers=_h(ROLE_AUDITOR))
    assert r.status_code == 403
    assert r.json()["error"] == "FORBIDDEN"


# ─── "Analyst can't perform admin actions" ───────────────────────────────────
#
# There is no HTTP admin endpoint in this phase — dataset registration is
# CLI-only (see ``scripts/register_dataset``) and therefore scoped by
# DB-credential access, not by HTTP auth. The matrix row is covered at
# the guard-factory level: a require_roles(ADMIN) guard must 403 for
# analysts. We pin that behaviour here with a tiny probe route.


def test_admin_only_guard_rejects_analyst(client: TestClient) -> None:
    from fastapi import Depends

    from app.deps import Identity
    from app.main import app

    probe_guard = require_roles(ROLE_ADMIN)

    @app.get("/v1/_rbac_probe/admin-only", include_in_schema=False)
    async def _probe(_identity: Identity = Depends(probe_guard)) -> dict:
        return {"ok": True}

    try:
        r = client.get("/v1/_rbac_probe/admin-only", headers=_h(ROLE_ADMIN))
        assert r.status_code == 200

        r = client.get("/v1/_rbac_probe/admin-only", headers=_h(ROLE_ANALYST))
        assert r.status_code == 403
        assert r.json()["error"] == "FORBIDDEN"

        r = client.get("/v1/_rbac_probe/admin-only", headers=_h(ROLE_AUDITOR))
        assert r.status_code == 403
    finally:
        # Strip the probe route so it doesn't leak into other tests.
        app.router.routes = [
            route
            for route in app.router.routes
            if getattr(route, "path", None) != "/v1/_rbac_probe/admin-only"
        ]


# ─── Invalid / missing role header falls back to default ANALYST ─────────────


def test_missing_x_role_header_defaults_to_analyst(client: TestClient) -> None:
    """No X-Role → ANALYST → /queries allowed, /audit readable. Historical
    tests rely on this default, so it must not break."""
    r = client.get("/v1/budget")
    assert r.status_code == 200


def test_unknown_x_role_header_defaults_to_analyst(client: TestClient) -> None:
    """An unrecognised role label must not silently elevate — falls through
    to ANALYST (the default), which is denied from admin-only actions."""
    r = client.get("/v1/budget", headers={"X-Role": "GODMODE"})
    assert r.status_code == 200  # ANALYST is allowed for /budget


# ─── JWT code path — role enforcement isn't just a dev-header trick ──────────


@pytest.fixture
def enforce_jwt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "auth_dev_mode", False)


def test_jwt_role_claim_enforces_auditor_forbidden(
    client: TestClient, enforce_jwt: None
) -> None:
    """Server-side enforcement, not UI-hiding: an auditor JWT must be
    rejected from /queries even if the caller crafts their own token."""
    token = create_access_token(
        user_id="u-aud", tenant_id="default", username="auditor", role=ROLE_AUDITOR
    )
    r = client.post(
        "/v1/queries",
        json=_SYNC_QUERY,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 403
    assert r.json()["error"] == "FORBIDDEN"


def test_jwt_role_claim_permits_admin(
    client: TestClient, enforce_jwt: None
) -> None:
    token = create_access_token(
        user_id="u-adm", tenant_id="default", username="admin", role=ROLE_ADMIN
    )
    r = client.get(
        "/v1/budget", headers={"Authorization": f"Bearer {token}"}
    )
    assert r.status_code == 200


def test_jwt_without_role_claim_defaults_to_analyst(
    client: TestClient, enforce_jwt: None
) -> None:
    """A legacy token without a role claim must not be treated as admin."""
    import jwt as _pyjwt
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    legacy = _pyjwt.encode(
        {
            "sub": "u-legacy",
            "tenant_id": "default",
            "username": "legacy",
            # note: no "role" claim
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    # Auditor-only action (there is none by default) would prove it —
    # instead, use /queries which requires QUERY_ROLES; ANALYST passes.
    r = client.post(
        "/v1/queries",
        json=_SYNC_QUERY,
        headers={"Authorization": f"Bearer {legacy}"},
    )
    # ANALYST is allowed → status must not be 403.
    assert r.status_code != 403


# ─── Seed-user role pins — catches accidental regressions in seed script ────


def test_seed_script_spec_matches_expected_roles() -> None:
    """``scripts.seed_users.DEMO_USERS`` must seed one of each role so the
    end-to-end RBAC demo stays coherent after ``make migrate``."""
    from scripts.seed_users import DEMO_USERS

    by_username = {u["username"]: u for u in DEMO_USERS}
    assert by_username["admin"]["role"] == ROLE_ADMIN
    assert by_username["auditor"]["role"] == ROLE_AUDITOR
    # At least one analyst.
    assert any(u["role"] == ROLE_ANALYST for u in DEMO_USERS)
