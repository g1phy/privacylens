"""
Per-request context propagation.

The FastAPI request middleware in :mod:`app.main` stores the request_id on
``request.state``. Deep call sites (``pipeline.run_dp_query`` → shadow
accountant) can't cleanly reach the ``Request`` object without threading
it through every layer, so we also publish the value through a
``ContextVar``: the middleware sets it, anyone can read it.

Only ``request_id`` is exposed today — tenant/user come through the
``Identity`` object that is already plumbed end-to-end. Add more fields
here only if a later phase needs them without a handler-signature change.
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Optional

_request_id: ContextVar[Optional[str]] = ContextVar("request_id", default=None)


def set_request_id(value: Optional[str]) -> None:
    _request_id.set(value)


def get_request_id() -> Optional[str]:
    return _request_id.get()
