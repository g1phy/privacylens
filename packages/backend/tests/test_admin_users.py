"""
Phase B admin user-management tests.

Covers ``GET /v1/admin/users`` and ``POST /v1/admin/users`` end-to-end:

* role gating — only ADMIN may list / create
* tenant scoping — admins in tenant A can't see / target tenant B
* duplicate username → 409 with ``error: "duplicate_username"``
* role validation — invalid role → 422
* password handling — hash never echoed, plaintext verifies via auth
* audit emission — ``user_created`` event lands in the audit log

Tests run under the in-memory backend (see conftest.py) so they don't
need PostgreSQL; the user_repository memory + DB backends share the
same observable contract.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core import audit_store, user_repository
from app.core.auth import verify_password
from app.core.roles import ROLE_ADMIN, ROLE_ANALYST, ROLE_AUDITOR


def _admin_headers(tenant: str = "acme", user: str = "u-admin") -> dict[str, str]:
    return {
        "X-Role": ROLE_ADMIN,
        "X-User-Id": user,
        "X-Tenant-Id": tenant,
    }


def _non_admin_headers(role: str, tenant: str = "acme") -> dict[str, str]:
    return {
        "X-Role": role,
        "X-User-Id": f"u-{role.lower()}",
        "X-Tenant-Id": tenant,
    }


# ─── Listing ────────────────────────────────────────────────────────────────


def test_list_users_empty_returns_empty_array(client: TestClient) -> None:
    r = client.get("/v1/admin/users", headers=_admin_headers())
    assert r.status_code == 200, r.text
    assert r.json() == {"users": []}


def test_list_users_returns_seeded_users_in_caller_tenant(
    client: TestClient,
) -> None:
    user_repository.create_user(
        username="alice",
        password="alice-pass",
        role=ROLE_ANALYST,
        tenant_id="acme",
    )
    user_repository.create_user(
        username="bob",
        password="bob-pass-12",
        role=ROLE_AUDITOR,
        tenant_id="acme",
    )

    r = client.get("/v1/admin/users", headers=_admin_headers(tenant="acme"))
    assert r.status_code == 200
    body = r.json()
    usernames = [u["username"] for u in body["users"]]
    assert usernames == ["alice", "bob"]
    # Sanity: the wire model never carries the password hash.
    for entry in body["users"]:
        assert "password_hash" not in entry
        assert "password" not in entry
        assert entry["tenant_id"] == "acme"
        assert "user_id" in entry
        assert "created_at" in entry


def test_list_users_is_tenant_scoped(client: TestClient) -> None:
    """An admin in tenant A must not see accounts in tenant B."""
    user_repository.create_user(
        username="acme-alice",
        password="acme-pw-123",
        role=ROLE_ANALYST,
        tenant_id="acme",
    )
    user_repository.create_user(
        username="globex-zach",
        password="globex-pw-12",
        role=ROLE_ANALYST,
        tenant_id="globex",
    )

    r = client.get("/v1/admin/users", headers=_admin_headers(tenant="acme"))
    body = r.json()
    usernames = [u["username"] for u in body["users"]]
    assert usernames == ["acme-alice"]


# ─── Auth gating ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("role", [ROLE_ANALYST, ROLE_AUDITOR])
def test_list_users_forbidden_for_non_admins(client: TestClient, role: str) -> None:
    r = client.get("/v1/admin/users", headers=_non_admin_headers(role))
    assert r.status_code == 403
    assert r.json()["error"] == "FORBIDDEN"


@pytest.mark.parametrize("role", [ROLE_ANALYST, ROLE_AUDITOR])
def test_create_user_forbidden_for_non_admins(client: TestClient, role: str) -> None:
    r = client.post(
        "/v1/admin/users",
        headers=_non_admin_headers(role),
        json={"username": "x", "password": "12345678", "role": ROLE_ANALYST},
    )
    assert r.status_code == 403
    # The user was not persisted.
    assert user_repository.list_users() == []


# ─── Create — happy path ────────────────────────────────────────────────────


def test_create_user_persists_and_returns_sanitised_record(
    client: TestClient,
) -> None:
    r = client.post(
        "/v1/admin/users",
        headers=_admin_headers(tenant="acme", user="u-admin"),
        json={
            "username": "carol",
            "password": "carolpass1",
            "role": ROLE_ANALYST,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["username"] == "carol"
    assert body["role"] == ROLE_ANALYST
    assert body["tenant_id"] == "acme"
    assert "user_id" in body and body["user_id"]
    assert "password_hash" not in body
    assert "password" not in body

    # Stored in the same tenant as the caller, not whatever the body said.
    records = user_repository.list_users(tenant_id="acme")
    assert len(records) == 1
    assert records[0].username == "carol"


def test_create_user_hashes_password_and_verifies(client: TestClient) -> None:
    r = client.post(
        "/v1/admin/users",
        headers=_admin_headers(),
        json={
            "username": "dora",
            "password": "dora-secret-1",
            "role": ROLE_ADMIN,
        },
    )
    assert r.status_code == 201

    # Pull the raw memory record so we can sanity-check the hash format.
    from app.core.user_repository import _memory_users  # type: ignore

    raw = next(iter(_memory_users.values()))
    assert raw.password_hash != "dora-secret-1"  # not stored plaintext
    assert verify_password("dora-secret-1", raw.password_hash) is True
    assert verify_password("wrong-password", raw.password_hash) is False


def test_create_user_normalises_role_case(client: TestClient) -> None:
    """``role=admin`` (lower-case) → stored as ``ADMIN``."""
    r = client.post(
        "/v1/admin/users",
        headers=_admin_headers(),
        json={
            "username": "elliot",
            "password": "elliot-pw-1",
            "role": "admin",
        },
    )
    assert r.status_code == 201
    assert r.json()["role"] == ROLE_ADMIN


def test_create_user_forces_caller_tenant(client: TestClient) -> None:
    """Admin in tenant A can't bootstrap an account in tenant B."""
    r = client.post(
        "/v1/admin/users",
        headers=_admin_headers(tenant="acme"),
        json={
            "username": "frank",
            "password": "frankpass1",
            "role": ROLE_ANALYST,
        },
    )
    assert r.status_code == 201
    assert r.json()["tenant_id"] == "acme"

    # And the user is invisible to a globex admin.
    r = client.get(
        "/v1/admin/users", headers=_admin_headers(tenant="globex")
    )
    assert {u["username"] for u in r.json()["users"]} == set()


# ─── Create — validation errors ─────────────────────────────────────────────


def test_create_user_short_password_returns_422(client: TestClient) -> None:
    r = client.post(
        "/v1/admin/users",
        headers=_admin_headers(),
        json={"username": "gary", "password": "short", "role": ROLE_ANALYST},
    )
    assert r.status_code == 422


def test_create_user_empty_username_returns_422(client: TestClient) -> None:
    r = client.post(
        "/v1/admin/users",
        headers=_admin_headers(),
        json={"username": "", "password": "longenough", "role": ROLE_ANALYST},
    )
    assert r.status_code == 422


def test_create_user_unknown_role_returns_422(client: TestClient) -> None:
    r = client.post(
        "/v1/admin/users",
        headers=_admin_headers(),
        json={
            "username": "harry",
            "password": "harrypass1",
            "role": "ROOT",
        },
    )
    assert r.status_code == 422


# ─── Create — duplicate path ────────────────────────────────────────────────


def test_create_user_duplicate_username_returns_409(client: TestClient) -> None:
    body = {
        "username": "ivy",
        "password": "ivypassword",
        "role": ROLE_ANALYST,
    }
    first = client.post(
        "/v1/admin/users", headers=_admin_headers(), json=body
    )
    assert first.status_code == 201

    second = client.post(
        "/v1/admin/users", headers=_admin_headers(), json=body
    )
    assert second.status_code == 409
    payload = second.json()
    assert payload["error"] == "duplicate_username"
    # The frontend keys off details.username for inline error placement.
    assert payload.get("details", {}).get("username") == "ivy"
    assert "ivy" in payload["message"]


# ─── Audit emission ─────────────────────────────────────────────────────────


def test_create_user_emits_user_created_audit(client: TestClient) -> None:
    r = client.post(
        "/v1/admin/users",
        headers=_admin_headers(tenant="acme", user="u-admin"),
        json={
            "username": "jules",
            "password": "julespass1",
            "role": ROLE_ANALYST,
        },
    )
    assert r.status_code == 201
    new_user_id = r.json()["user_id"]

    entries, _ = audit_store.get_entries(
        limit=10, tenant_id="acme", user_id="u-admin"
    )
    user_created = [e for e in entries if e.event_type == "user_created"]
    assert len(user_created) == 1
    event = user_created[0]
    # Synthetic query_id is "user:<new_user_uuid>" so the row is
    # identifiable in the audit table even though it's not query-scoped.
    assert event.query_id == f"user:{new_user_id}"
    assert event.epsilon_spent == 0.0


def test_create_user_audit_not_emitted_on_duplicate(
    client: TestClient,
) -> None:
    body = {
        "username": "kara",
        "password": "karapassword",
        "role": ROLE_ANALYST,
    }
    client.post("/v1/admin/users", headers=_admin_headers(), json=body)
    client.post("/v1/admin/users", headers=_admin_headers(), json=body)

    entries, _ = audit_store.get_entries(
        limit=20, tenant_id="acme", user_id="u-admin"
    )
    # Exactly one user_created event — the duplicate POST returned 409
    # before reaching the audit emission step.
    user_created = [e for e in entries if e.event_type == "user_created"]
    assert len(user_created) == 1
