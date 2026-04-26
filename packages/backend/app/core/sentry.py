"""
Thin wrapper around sentry-sdk.

Goals:
  * ``init_sentry()`` is a no-op when ``SENTRY_DSN`` is empty — local dev
    and tests stay untouched and no network calls are made.
  * When a DSN is configured, unhandled exceptions propagate to Sentry via
    the FastAPI/Starlette integrations. Our per-request middleware attaches
    request_id / path / method / user / tenant tags so events are
    actionable.
  * We never ship request bodies or JWTs to Sentry. ``send_default_pii`` is
    False, and our ``before_send`` strips Authorization headers defensively
    in case a future integration adds them.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator, Optional

import sentry_sdk
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.starlette import StarletteIntegration

from app.config import settings

logger = logging.getLogger(__name__)

_initialised: bool = False


def _scrub(event: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any]:
    """Defensive scrub — drop auth headers even if an integration adds them."""
    try:
        request = event.get("request") or {}
        headers = request.get("headers") or {}
        if isinstance(headers, dict):
            for key in list(headers.keys()):
                if key.lower() in ("authorization", "cookie", "x-api-key"):
                    headers[key] = "[Filtered]"
    except Exception:
        pass
    return event


def init_sentry() -> bool:
    """Initialise Sentry once. Returns True iff the SDK was activated."""
    global _initialised
    if _initialised:
        return True
    if not settings.sentry_dsn:
        logger.info("Sentry disabled (SENTRY_DSN is empty)")
        return False

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.sentry_environment,
        traces_sample_rate=float(settings.sentry_traces_sample_rate),
        # Don't auto-attach user ip / cookies. Our middleware sets exactly
        # the tags we want.
        send_default_pii=False,
        integrations=[StarletteIntegration(), FastApiIntegration()],
        before_send=_scrub,
    )
    _initialised = True
    logger.info(
        "Sentry initialised (environment=%s, traces_sample_rate=%s)",
        settings.sentry_environment,
        settings.sentry_traces_sample_rate,
    )
    return True


def is_active() -> bool:
    return _initialised


@contextmanager
def request_scope(
    *,
    request_id: str,
    path: str,
    method: str,
    user_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
) -> Iterator[None]:
    """Push request tags onto the active Sentry scope.

    Safe to call when Sentry is disabled — ``sentry_sdk`` still exposes
    ``push_scope``; it's just a no-op hub.
    """
    with sentry_sdk.push_scope() as scope:
        scope.set_tag("request_id", request_id)
        scope.set_tag("path", path)
        scope.set_tag("http.method", method)
        if user_id:
            scope.set_user({"id": user_id})
        if tenant_id:
            scope.set_tag("tenant_id", tenant_id)
        yield


def attach_query_id(query_id: str) -> None:
    """Tag the current scope with the in-flight query_id for later errors."""
    try:
        sentry_sdk.set_tag("query_id", query_id)
    except Exception:
        pass


def capture_exception(exc: BaseException) -> None:
    """Explicitly report an exception (use sparingly — unhandled errors auto-capture)."""
    if _initialised:
        sentry_sdk.capture_exception(exc)
