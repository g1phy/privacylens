"""
Async Redis client with lazy init + graceful fallback.

One module-level client shared by the whole app. Initialised on FastAPI
startup and closed on shutdown. When ``REDIS_URL`` is empty or the ping
fails, ``get_client()`` returns ``None`` and callers fall back to their
in-process implementations. This keeps the test suite (which sets
``REDIS_URL=""``) and single-replica dev runs working.
"""
from __future__ import annotations

import logging
from typing import Optional

import redis.asyncio as aioredis

from app.config import settings

logger = logging.getLogger(__name__)

# Namespace every key so `FLUSHDB` or a shared Redis never collides.
KEY_PREFIX = "privacylens:"

_client: Optional[aioredis.Redis] = None
_live: bool = False


async def init_redis() -> None:
    """Connect + ping; on failure, leave the client unavailable (no raise)."""
    global _client, _live
    if not settings.redis_url:
        _client, _live = None, False
        logger.info("Redis disabled (REDIS_URL is empty) — using in-memory fallbacks")
        return

    client = aioredis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_timeout=2.0,
        socket_connect_timeout=2.0,
    )
    try:
        await client.ping()
        _client, _live = client, True
        logger.info("Redis connected at %s", settings.redis_url)
    except Exception as exc:
        logger.warning(
            "Redis unavailable at %s (%s) — falling back to in-memory state",
            settings.redis_url,
            exc,
        )
        try:
            await client.aclose()
        except Exception:
            pass
        _client, _live = None, False


async def close_redis() -> None:
    global _client, _live
    if _client is not None:
        try:
            await _client.aclose()
        except Exception:
            pass
    _client, _live = None, False


def get_client() -> Optional[aioredis.Redis]:
    """Return the live client, or ``None`` if Redis is disabled/unreachable."""
    return _client if _live else None


def is_available() -> bool:
    return _live


def make_pubsub_client() -> Optional[aioredis.Redis]:
    """Return a fresh client suitable for blocking pub/sub reads.

    The shared client above uses ``socket_timeout=2.0`` so individual commands
    fail fast, but that same timeout also breaks long-lived reads like
    ``pubsub.listen()`` — any quiet stretch longer than 2s raises
    ``TimeoutError``. Subscribers need their own connection with no socket
    timeout. Returns ``None`` if Redis is disabled.
    """
    if not settings.redis_url or not _live:
        return None
    return aioredis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_timeout=None,
        socket_connect_timeout=2.0,
    )
