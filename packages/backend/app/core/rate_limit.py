"""
Fixed-window rate limiter for mutating query endpoints.

Limits each (tenant, user) to ``rate_limit_requests_per_minute`` requests per
one-minute wall-clock window. The window is identified by
``floor(unix_ts / 60)``; the limit resets automatically at the minute boundary.

Storage:
  - Redis (preferred): ``privacylens:rl:{tenant}:{user}:{minute}`` counter,
    atomically incremented via ``INCR`` + ``EXPIRE`` in a pipeline. Shared
    across replicas.
  - In-process fallback: per-process dict of counters. Used when Redis is
    disabled or unreachable. Each replica then enforces the limit
    independently (degraded, but every replica still caps abuse).

Use by FastAPI dependency:

    @router.post(..., dependencies=[Depends(enforce_query_rate_limit)])

When the limit is exceeded, ``HTTPException(429)`` is raised.
"""
from __future__ import annotations

import logging
import time
from typing import Tuple

from fastapi import Depends, HTTPException, status

from app.config import settings
from app.core import redis_client
from app.deps import Identity, get_current_identity

logger = logging.getLogger(__name__)

_KEY_PREFIX = f"{redis_client.KEY_PREFIX}rl:"
_WINDOW_SECONDS = 60

# In-process fallback counters. Keyed by (tenant, user, minute_bucket).
_LOCAL_COUNTERS: dict[tuple[str, str, int], int] = {}


def _minute_bucket(now: float | None = None) -> int:
    return int((now if now is not None else time.time()) // _WINDOW_SECONDS)


def reset_for_testing() -> None:
    """Clear the in-process counter. Only for use in test fixtures."""
    _LOCAL_COUNTERS.clear()


async def check_and_increment(
    tenant_id: str, user_id: str, limit: int
) -> Tuple[bool, int]:
    """Increment the caller's counter; return ``(allowed, current_count)``.

    ``allowed`` is False iff the post-increment count exceeds ``limit``.
    """
    bucket = _minute_bucket()
    client = redis_client.get_client()
    if client is not None:
        try:
            key = f"{_KEY_PREFIX}{tenant_id}:{user_id}:{bucket}"
            pipe = client.pipeline()
            pipe.incr(key, 1)
            pipe.expire(key, _WINDOW_SECONDS * 2)
            results = await pipe.execute()
            count = int(results[0])
            return (count <= limit, count)
        except Exception as exc:
            logger.warning("Rate-limit Redis path failed (%s); using local", exc)

    local_key = (tenant_id, user_id, bucket)
    count = _LOCAL_COUNTERS.get(local_key, 0) + 1
    _LOCAL_COUNTERS[local_key] = count
    # Opportunistic cleanup: drop old buckets so the dict doesn't grow forever.
    stale = [k for k in _LOCAL_COUNTERS if k[2] < bucket - 1]
    for k in stale:
        _LOCAL_COUNTERS.pop(k, None)
    return (count <= limit, count)


async def enforce_query_rate_limit(
    identity: Identity = Depends(get_current_identity),
) -> Identity:
    """FastAPI dependency — 429 when the per-minute limit is exceeded.

    Returns the resolved Identity so callers that already depend on it can
    chain this dependency without re-resolving auth.
    """
    if not settings.rate_limit_enabled:
        return identity

    limit = int(settings.rate_limit_requests_per_minute)
    allowed, _count = await check_and_increment(
        identity.tenant_id, identity.user_id, limit
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Rate limit exceeded: {limit} requests/minute per user. "
                "Try again in a few seconds."
            ),
            headers={"Retry-After": str(_WINDOW_SECONDS)},
        )
    return identity
