"""
Sentry wiring tests.

Sentry is never activated in the test suite — ``SENTRY_DSN`` is left empty
by default. These tests verify:

  * ``init_sentry()`` is a no-op when the DSN is unset (no network call).
  * The ``request_scope`` context manager runs regardless of DSN state, so
    request middleware never crashes.
  * The ``_scrub`` before-send hook strips Authorization-style headers.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core import sentry as sentry_mod


def test_init_sentry_is_noop_without_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "sentry_dsn", "", raising=False)
    # Reset internal flag so the test doesn't depend on test order.
    monkeypatch.setattr(sentry_mod, "_initialised", False, raising=False)
    assert sentry_mod.init_sentry() is False
    assert sentry_mod.is_active() is False


def test_request_scope_does_not_raise_when_disabled() -> None:
    # Sentry SDK exposes push_scope even on the default no-op hub, so this
    # must succeed with no active client.
    with sentry_mod.request_scope(
        request_id="req-1",
        path="/v1/health",
        method="GET",
        user_id="u",
        tenant_id="t",
    ):
        pass


def test_attach_query_id_is_safe_when_disabled() -> None:
    sentry_mod.attach_query_id("q-123")  # no-op, must not raise


def test_scrub_filters_auth_headers() -> None:
    event = {
        "request": {
            "headers": {
                "Authorization": "Bearer super-secret",
                "Cookie": "session=abc",
                "X-API-Key": "k1",
                "User-Agent": "test/1.0",
            }
        }
    }
    cleaned = sentry_mod._scrub(event, {})
    headers = cleaned["request"]["headers"]
    assert headers["Authorization"] == "[Filtered]"
    assert headers["Cookie"] == "[Filtered]"
    assert headers["X-API-Key"] == "[Filtered]"
    # Non-sensitive headers pass through untouched.
    assert headers["User-Agent"] == "test/1.0"


def test_scrub_tolerates_missing_headers() -> None:
    # Event with no request/headers should pass through without raising.
    assert sentry_mod._scrub({}, {}) == {}
    assert sentry_mod._scrub({"request": {}}, {}) == {"request": {}}


def test_request_id_header_round_trip(client: TestClient) -> None:
    """Request-context middleware echoes X-Request-Id back on responses."""
    r = client.get("/v1/health", headers={"X-Request-Id": "test-rid-42"})
    assert r.status_code == 200
    assert r.headers.get("X-Request-Id") == "test-rid-42"


def test_request_id_is_generated_when_missing(client: TestClient) -> None:
    r = client.get("/v1/health")
    assert r.status_code == 200
    assert r.headers.get("X-Request-Id")  # non-empty uuid
