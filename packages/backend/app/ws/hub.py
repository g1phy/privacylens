"""
WebSocket connection manager — Redis pub/sub fan-out across replicas.

Channels (logical, client-facing):
  "budget"           — all connected clients (auto-subscribed on connect)
  "query:{query_id}" — per-query progress and completion events

Cross-replica delivery:
  Every ``broadcast`` call publishes to Redis channel ``ws:<logical>`` when
  Redis is available. A single background subscriber per replica runs
  ``PSUBSCRIBE ws:*``, receives published messages (including its own),
  and dispatches them to locally-connected sockets. There is exactly one
  delivery path per event — publish then local-dispatch-via-subscriber —
  so no duplicates reach clients.

Fallback (dev / tests / single-replica):
  When ``REDIS_URL`` is empty or Redis is unreachable, ``broadcast`` skips
  Redis and delivers directly to local sockets. Callers see no difference.

Reconnect:
  The subscriber loop catches transient errors, closes the pubsub, and
  re-subscribes with exponential backoff (1s → 30s cap). Cancellation on
  shutdown is cooperative via ``stop_subscriber``.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Optional

from starlette.websockets import WebSocket, WebSocketState

from app.core import metrics as app_metrics
from app.core import redis_client

logger = logging.getLogger(__name__)

# Redis channel prefix for WS events. A single pattern (``ws:*``) covers both
# the global ``budget`` channel and the per-query ``query:<id>`` channels.
REDIS_CHANNEL_PREFIX = "ws:"


class ConnectionManager:
    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        # channel name → set of WebSocket connections subscribed to it
        self._channels: dict[str, set[WebSocket]] = {}
        self._lock = asyncio.Lock()
        self._subscriber_task: Optional[asyncio.Task[None]] = None
        self._stopping: bool = False

    # ── Connection lifecycle ─────────────────────────────────────────────────

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            was_new = ws not in self._connections
            self._connections.add(ws)
            # Every connection auto-subscribes to the global budget channel
            self._channels.setdefault("budget", set()).add(ws)
        if was_new:
            app_metrics.WS_CONNECTIONS.inc()
        logger.debug("WS connect: %d active connections", len(self._connections))

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            was_present = ws in self._connections
            self._connections.discard(ws)
            for subscribers in self._channels.values():
                subscribers.discard(ws)
        if was_present:
            app_metrics.WS_CONNECTIONS.dec()
        logger.debug("WS disconnect: %d active connections", len(self._connections))

    async def subscribe(self, ws: WebSocket, channel: str) -> None:
        async with self._lock:
            self._channels.setdefault(channel, set()).add(ws)

    async def unsubscribe(self, ws: WebSocket, channel: str) -> None:
        async with self._lock:
            if channel in self._channels:
                self._channels[channel].discard(ws)

    # ── Broadcast API (publish path) ────────────────────────────────────────

    async def broadcast(self, channel: str, event: dict[str, Any]) -> None:
        """Publish an event to subscribers on ``channel`` across all replicas.

        With Redis: publish to ``ws:<channel>``. The replica-local subscriber
        receives it and delivers to local sockets — so every replica (this
        one included) dispatches exactly once.

        Without Redis: dispatch directly to local sockets. Single-replica
        behavior is preserved for dev and the test suite.
        """
        client = redis_client.get_client()
        if client is not None:
            try:
                await client.publish(
                    f"{REDIS_CHANNEL_PREFIX}{channel}",
                    json.dumps(event),
                )
                return
            except Exception as exc:
                logger.warning(
                    "WS publish to Redis failed (%s); delivering locally only", exc,
                )
        await self._dispatch_local(channel, event)

    async def broadcast_query(self, query_id: str, event: dict[str, Any]) -> None:
        """Broadcast a query-scoped event."""
        await self.broadcast(f"query:{query_id}", event)

    def active_count(self) -> int:
        return len(self._connections)

    # ── Local dispatch (subscribe path) ─────────────────────────────────────

    async def _dispatch_local(self, channel: str, event: dict[str, Any]) -> None:
        """Deliver ``event`` to every local WebSocket subscribed to ``channel``."""
        payload = json.dumps(event)
        async with self._lock:
            recipients = list(self._channels.get(channel, set()))

        dead: list[WebSocket] = []
        for ws in recipients:
            try:
                if ws.client_state == WebSocketState.CONNECTED:
                    await ws.send_text(payload)
            except Exception:
                dead.append(ws)

        if dead:
            removed = 0
            async with self._lock:
                for ws in dead:
                    if ws in self._connections:
                        removed += 1
                    self._connections.discard(ws)
                    for subscribers in self._channels.values():
                        subscribers.discard(ws)
            for _ in range(removed):
                app_metrics.WS_CONNECTIONS.dec()

    # ── Redis subscriber lifecycle ──────────────────────────────────────────

    async def start_subscriber(self) -> None:
        """Start the background pub/sub subscriber (no-op if Redis is off)."""
        if self._subscriber_task is not None and not self._subscriber_task.done():
            return
        if redis_client.get_client() is None:
            logger.info(
                "WS pub/sub disabled (no Redis) — using single-replica local broadcast",
            )
            return
        self._stopping = False
        self._subscriber_task = asyncio.create_task(
            self._subscriber_loop(), name="ws-redis-subscriber",
        )

    async def stop_subscriber(self) -> None:
        """Cancel the subscriber cleanly. Idempotent."""
        self._stopping = True
        task = self._subscriber_task
        self._subscriber_task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass

    async def _subscriber_loop(self) -> None:
        """Listen to ``ws:*`` on Redis and fan out to local sockets.

        Reconnects on transient errors with capped exponential backoff. Exits
        cleanly when ``stop_subscriber`` is called or the client goes away.
        """
        backoff = 1.0
        pattern = f"{REDIS_CHANNEL_PREFIX}*"
        while not self._stopping:
            # Dedicated client per reconnect cycle — the shared client's 2s
            # socket_timeout would kill long-lived pubsub reads.
            client = redis_client.make_pubsub_client()
            if client is None:
                logger.info("WS pub/sub: Redis unavailable, exiting subscriber")
                return

            pubsub = None
            try:
                pubsub = client.pubsub()
                await pubsub.psubscribe(pattern)
                logger.info("WS pub/sub: subscribed to %r", pattern)
                backoff = 1.0

                async for msg in pubsub.listen():
                    if self._stopping:
                        break
                    if msg.get("type") != "pmessage":
                        continue
                    channel_raw = msg.get("channel") or ""
                    if isinstance(channel_raw, bytes):
                        channel_raw = channel_raw.decode("utf-8", "replace")
                    if not channel_raw.startswith(REDIS_CHANNEL_PREFIX):
                        continue
                    logical = channel_raw[len(REDIS_CHANNEL_PREFIX):]

                    data_raw = msg.get("data") or ""
                    if isinstance(data_raw, bytes):
                        data_raw = data_raw.decode("utf-8", "replace")
                    try:
                        event = json.loads(data_raw)
                    except (json.JSONDecodeError, TypeError):
                        logger.warning(
                            "WS pub/sub: dropping non-JSON payload on %s", channel_raw,
                        )
                        continue

                    await self._dispatch_local(logical, event)

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "WS pub/sub subscriber error (%s); reconnecting in %.1fs",
                    exc, backoff,
                )
                try:
                    await asyncio.sleep(backoff)
                except asyncio.CancelledError:
                    raise
                backoff = min(backoff * 2, 30.0)
            finally:
                if pubsub is not None:
                    try:
                        await pubsub.punsubscribe(pattern)
                    except Exception:
                        pass
                    try:
                        await pubsub.aclose()
                    except Exception:
                        pass
                try:
                    await client.aclose()
                except Exception:
                    pass


# Singleton used by all API modules
manager = ConnectionManager()
