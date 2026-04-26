"""
JWT auth tests — exercise deps.get_current_identity in both modes.

These tests don't touch the `users` table: the login endpoint needs
STORAGE_BACKEND=db (Postgres) which isn't available in the suite. Instead,
we mint a token directly via app.core.auth.create_access_token and verify
that protected endpoints accept / reject it as expected.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core.auth import (
    create_access_token,
    hash_password,
    verify_password,
)


# ─── Password hashing ─────────────────────────────────────────────────────────


def test_password_hash_roundtrip() -> None:
    stored = hash_password("secret123")
    assert verify_password("secret123", stored) is True
    assert verify_password("wrong", stored) is False


def test_password_hash_is_unique_per_call() -> None:
    """Different salts → different stored strings even for the same password."""
    a = hash_password("same")
    b = hash_password("same")
    assert a != b


# ─── JWT decode via /v1/auth/me ───────────────────────────────────────────────


@pytest.fixture
def enforce_jwt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Flip AUTH_DEV_MODE off for a single test."""
    monkeypatch.setattr(settings, "auth_dev_mode", False)


def test_me_requires_authorization_header_when_enforced(
    client: TestClient, enforce_jwt: None
) -> None:
    r = client.get("/v1/auth/me")
    assert r.status_code == 401


def test_me_rejects_invalid_token_when_enforced(
    client: TestClient, enforce_jwt: None
) -> None:
    r = client.get(
        "/v1/auth/me", headers={"Authorization": "Bearer not-a-jwt"}
    )
    assert r.status_code == 401


def test_me_accepts_valid_token_when_enforced(
    client: TestClient, enforce_jwt: None
) -> None:
    token = create_access_token(
        user_id="u-1", tenant_id="acme", username="alice", role="ANALYST"
    )
    r = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == "u-1"
    assert body["tenant_id"] == "acme"


def test_protected_endpoint_rejects_anonymous_when_enforced(
    client: TestClient, enforce_jwt: None
) -> None:
    """GET /v1/budget goes through get_current_identity → must 401 without auth."""
    r = client.get("/v1/budget")
    assert r.status_code == 401


def test_protected_endpoint_accepts_jwt_when_enforced(
    client: TestClient, enforce_jwt: None
) -> None:
    token = create_access_token(
        user_id="u-42", tenant_id="default", username="alice", role="ANALYST"
    )
    r = client.get("/v1/budget", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == "u-42"
    assert body["tenant_id"] == "default"


# ─── Dev-mode fallback ────────────────────────────────────────────────────────


def test_dev_mode_falls_back_to_header_identity(client: TestClient) -> None:
    """Default test env has AUTH_DEV_MODE=true → anonymous access still works."""
    assert settings.auth_dev_mode is True
    r = client.get("/v1/budget")
    assert r.status_code == 200


def test_dev_mode_honours_x_user_id_header(client: TestClient) -> None:
    r = client.get(
        "/v1/budget",
        headers={"X-User-Id": "custom-user", "X-Tenant-Id": "custom-tenant"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == "custom-user"
    assert body["tenant_id"] == "custom-tenant"
