"""
Production startup guard tests.

The two guards in ``app.main._enforce_production_guards`` are the single
last line of defence against a misconfigured prod deployment serving
unauthenticated traffic. We test the function directly (not via app
boot) so the suite stays hermetic — restarting the FastAPI app with
``ENV=production`` would fight the test client fixture and have side
effects on Sentry / DB / Redis.

Coverage:
  * dev / staging / unset env → never raises (regardless of jwt secret)
  * production + AUTH_DEV_MODE=true → raises
  * production + default JWT_SECRET → raises
  * production + short JWT_SECRET → raises
  * production + AUTH_DEV_MODE=false + strong JWT_SECRET → ok
"""
from __future__ import annotations

import pytest

from app.config import settings
from app.main import (
    _DEFAULT_INSECURE_JWT_SECRET,
    _MIN_JWT_SECRET_BYTES,
    _enforce_production_guards,
)


@pytest.fixture
def settings_snapshot(monkeypatch: pytest.MonkeyPatch):
    """Restore settings.{env, auth_dev_mode, jwt_secret} after each test."""
    yield monkeypatch
    # monkeypatch's setattr is auto-reverted; nothing else to do.


# ─── Non-production environments are always allowed ─────────────────────────


@pytest.mark.parametrize("env_value", ["development", "test", "staging", ""])
def test_non_production_env_never_raises(
    env_value: str, settings_snapshot: pytest.MonkeyPatch
) -> None:
    settings_snapshot.setattr(settings, "env", env_value)
    settings_snapshot.setattr(settings, "auth_dev_mode", True)
    settings_snapshot.setattr(settings, "jwt_secret", _DEFAULT_INSECURE_JWT_SECRET)
    # No raise expected, even with the dangerous combo above.
    _enforce_production_guards()


# ─── Production guards fire ──────────────────────────────────────────────────


def test_production_refuses_auth_dev_mode(
    settings_snapshot: pytest.MonkeyPatch,
) -> None:
    settings_snapshot.setattr(settings, "env", "production")
    settings_snapshot.setattr(settings, "auth_dev_mode", True)
    settings_snapshot.setattr(settings, "jwt_secret", "x" * (_MIN_JWT_SECRET_BYTES + 4))
    with pytest.raises(RuntimeError, match="AUTH_DEV_MODE"):
        _enforce_production_guards()


def test_production_refuses_default_jwt_secret(
    settings_snapshot: pytest.MonkeyPatch,
) -> None:
    settings_snapshot.setattr(settings, "env", "production")
    settings_snapshot.setattr(settings, "auth_dev_mode", False)
    settings_snapshot.setattr(settings, "jwt_secret", _DEFAULT_INSECURE_JWT_SECRET)
    with pytest.raises(RuntimeError, match="shipped default"):
        _enforce_production_guards()


def test_production_refuses_short_jwt_secret(
    settings_snapshot: pytest.MonkeyPatch,
) -> None:
    settings_snapshot.setattr(settings, "env", "production")
    settings_snapshot.setattr(settings, "auth_dev_mode", False)
    # 31 bytes — one below the minimum.
    short_secret = "a" * (_MIN_JWT_SECRET_BYTES - 1)
    assert len(short_secret.encode("utf-8")) < _MIN_JWT_SECRET_BYTES
    settings_snapshot.setattr(settings, "jwt_secret", short_secret)
    with pytest.raises(RuntimeError, match="shorter than"):
        _enforce_production_guards()


def test_production_with_safe_settings_passes(
    settings_snapshot: pytest.MonkeyPatch,
) -> None:
    settings_snapshot.setattr(settings, "env", "production")
    settings_snapshot.setattr(settings, "auth_dev_mode", False)
    safe_secret = "z" * (_MIN_JWT_SECRET_BYTES + 8)
    settings_snapshot.setattr(settings, "jwt_secret", safe_secret)
    # No raise.
    _enforce_production_guards()


def test_dev_mode_check_fires_before_secret_check(
    settings_snapshot: pytest.MonkeyPatch,
) -> None:
    """When both guards would fire, AUTH_DEV_MODE is reported first.

    That ordering matters: dev-mode is the more dangerous footgun (it
    bypasses auth entirely), so the operator should see it first in
    their logs even if the secret is also broken.
    """
    settings_snapshot.setattr(settings, "env", "production")
    settings_snapshot.setattr(settings, "auth_dev_mode", True)
    settings_snapshot.setattr(settings, "jwt_secret", _DEFAULT_INSECURE_JWT_SECRET)
    with pytest.raises(RuntimeError) as exc_info:
        _enforce_production_guards()
    assert "AUTH_DEV_MODE" in str(exc_info.value)
    assert "JWT_SECRET" not in str(exc_info.value)
