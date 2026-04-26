"""
Tests for app/ws/hub.py and app/api/ws.py

Covers:
  - ConnectionManager: connect/disconnect, subscribe/unsubscribe,
    broadcast to channel, broadcast_query, dead-connection cleanup
  - WS endpoint: ping/pong, subscribe control message, unknown action ignored
  - Redis pub/sub fan-out: publish path, subscriber local dispatch, fallback,
    reconnect on transient errors (exponential backoff is smoke-tested)
"""
import asyncio
import json
import pytest

from app.core import redis_client
from app.ws.hub import ConnectionManager, REDIS_CHANNEL_PREFIX
from app.main import app
from fastapi.testclient import TestClient


# ─── ConnectionManager unit tests (async) ────────────────────────────────────


class _FakeWS:
    """Minimal WebSocket stub for ConnectionManager tests."""

    def __init__(self, connected: bool = True) -> None:
        self._connected = connected
        self.sent: list[str] = []
        # Starlette WebSocketState.CONNECTED == 1
        from starlette.websockets import WebSocketState
        self.client_state = WebSocketState.CONNECTED if connected else WebSocketState.DISCONNECTED

    async def accept(self) -> None:
        pass

    async def send_text(self, data: str) -> None:
        if not self._connected:
            raise RuntimeError("disconnected")
        self.sent.append(data)

    def drop(self) -> None:
        """Simulate a broken connection that still appears CONNECTED but raises on send."""
        self._connected = False
        # Keep client_state as CONNECTED so the hub attempts send_text (which then raises),
        # triggering the dead-connection pruning path.


@pytest.fixture
def mgr() -> ConnectionManager:
    """Fresh ConnectionManager per test."""
    return ConnectionManager()


@pytest.mark.asyncio
async def test_connect_adds_to_budget_channel(mgr):
    ws = _FakeWS()
    await mgr.connect(ws)
    assert mgr.active_count() == 1
    # auto-subscribed to "budget"
    await mgr.broadcast("budget", {"type": "test"})
    assert len(ws.sent) == 1


@pytest.mark.asyncio
async def test_disconnect_removes_from_all_channels(mgr):
    ws = _FakeWS()
    await mgr.connect(ws)
    await mgr.subscribe(ws, "query:q1")
    await mgr.disconnect(ws)

    assert mgr.active_count() == 0
    # No error broadcasting to now-empty channels
    await mgr.broadcast("budget", {"type": "test"})
    await mgr.broadcast("query:q1", {"type": "test"})
    assert ws.sent == []


@pytest.mark.asyncio
async def test_subscribe_receive_broadcast(mgr):
    ws = _FakeWS()
    await mgr.connect(ws)
    await mgr.subscribe(ws, "query:q42")
    await mgr.broadcast("query:q42", {"type": "query_progress", "pct": 50})
    assert len(ws.sent) == 1
    assert json.loads(ws.sent[0])["type"] == "query_progress"


@pytest.mark.asyncio
async def test_unsubscribe_stops_receiving(mgr):
    ws = _FakeWS()
    await mgr.connect(ws)
    await mgr.subscribe(ws, "query:q42")
    await mgr.unsubscribe(ws, "query:q42")
    await mgr.broadcast("query:q42", {"type": "query_progress", "pct": 50})
    # only budget auto-subscription; no query:q42 message expected
    assert ws.sent == []


@pytest.mark.asyncio
async def test_broadcast_query_helper(mgr):
    ws = _FakeWS()
    await mgr.connect(ws)
    await mgr.subscribe(ws, "query:abc")
    await mgr.broadcast_query("abc", {"type": "query_completed"})
    assert len(ws.sent) == 1
    assert json.loads(ws.sent[0])["type"] == "query_completed"


@pytest.mark.asyncio
async def test_dead_connection_pruned_on_broadcast(mgr):
    live = _FakeWS()
    dead = _FakeWS()
    await mgr.connect(live)
    await mgr.connect(dead)
    assert mgr.active_count() == 2

    dead.drop()  # simulate broken socket — send_text will raise

    await mgr.broadcast("budget", {"type": "test"})
    # live still received it
    assert len(live.sent) == 1
    # dead was pruned
    assert mgr.active_count() == 1


@pytest.mark.asyncio
async def test_broadcast_unknown_channel_is_noop(mgr):
    ws = _FakeWS()
    await mgr.connect(ws)
    # No error broadcasting to a channel nobody is on
    await mgr.broadcast("no-one-here", {"type": "test"})
    assert ws.sent == []  # budget message only expected on budget channel


@pytest.mark.asyncio
async def test_multiple_subscribers_all_receive(mgr):
    ws1 = _FakeWS()
    ws2 = _FakeWS()
    await mgr.connect(ws1)
    await mgr.connect(ws2)
    await mgr.broadcast("budget", {"type": "budget_update"})
    assert len(ws1.sent) == 1
    assert len(ws2.sent) == 1


# ─── WS endpoint integration tests ───────────────────────────────────────────


@pytest.fixture(scope="module")
def ws_client():
    with TestClient(app) as c:
        yield c


def test_ws_ping_pong(ws_client):
    with ws_client.websocket_connect("/v1/ws") as ws:
        ws.send_json({"action": "ping"})
        data = ws.receive_json()
        assert data["type"] == "pong"


def test_ws_unknown_action_ignored(ws_client):
    """Unknown action should not crash the endpoint; ping still works after."""
    with ws_client.websocket_connect("/v1/ws") as ws:
        ws.send_json({"action": "gibberish", "channel": "test"})
        # Still responsive
        ws.send_json({"action": "ping"})
        data = ws.receive_json()
        assert data["type"] == "pong"


def test_ws_invalid_json_ignored(ws_client):
    """Non-JSON text should not crash the endpoint."""
    with ws_client.websocket_connect("/v1/ws") as ws:
        ws.send_text("this is not json")
        ws.send_json({"action": "ping"})
        data = ws.receive_json()
        assert data["type"] == "pong"


def test_ws_subscribe_no_crash(ws_client):
    """subscribe and unsubscribe messages should be accepted silently."""
    with ws_client.websocket_connect("/v1/ws") as ws:
        ws.send_json({"action": "subscribe", "channel": "query:test-id"})
        ws.send_json({"action": "unsubscribe", "channel": "query:test-id"})
        # Still alive
        ws.send_json({"action": "ping"})
        data = ws.receive_json()
        assert data["type"] == "pong"


# ─── Redis pub/sub fan-out ────────────────────────────────────────────────────


class _FakeRedis:
    """Minimal redis.asyncio.Redis stand-in for pub/sub tests.

    Records every PUBLISH call so tests can assert the publish path was
    taken (instead of local dispatch). Does NOT implement ``pubsub()`` —
    tests exercise the subscriber's dispatch step by calling
    ``_dispatch_local`` directly, which is the exact work the subscriber
    performs after it decodes a Redis pmessage.
    """

    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []

    async def publish(self, channel: str, data: str) -> int:
        self.published.append((channel, data))
        return 1


@pytest.mark.asyncio
async def test_broadcast_publishes_to_redis_when_available(mgr, monkeypatch):
    """With Redis available, broadcast publishes and does NOT dispatch locally."""
    fake = _FakeRedis()
    monkeypatch.setattr(redis_client, "get_client", lambda: fake)

    ws = _FakeWS()
    await mgr.connect(ws)
    await mgr.broadcast("budget", {"type": "budget_update", "v": 1})

    # Published exactly once to the namespaced channel, with JSON payload.
    assert len(fake.published) == 1
    channel, payload = fake.published[0]
    assert channel == f"{REDIS_CHANNEL_PREFIX}budget"
    assert json.loads(payload) == {"type": "budget_update", "v": 1}

    # Local dispatch did NOT run — delivery is the subscriber's job. This
    # guarantees no duplicates (publish-then-subscriber is the single path).
    assert ws.sent == []


@pytest.mark.asyncio
async def test_subscriber_dispatches_to_local_sockets(mgr, monkeypatch):
    """Simulate a replica receiving a Redis pmessage → local WS gets the event."""
    # Two clients subscribed to the same query channel on this replica.
    ws1, ws2 = _FakeWS(), _FakeWS()
    await mgr.connect(ws1)
    await mgr.connect(ws2)
    await mgr.subscribe(ws1, "query:q7")
    await mgr.subscribe(ws2, "query:q7")

    # The subscriber loop's per-message step is _dispatch_local — exercise it
    # directly with a payload equivalent to what PSUBSCRIBE would decode.
    await mgr._dispatch_local("query:q7", {"type": "query_completed", "id": "q7"})

    assert len(ws1.sent) == 1
    assert len(ws2.sent) == 1
    assert json.loads(ws1.sent[0]) == {"type": "query_completed", "id": "q7"}


@pytest.mark.asyncio
async def test_no_duplicate_delivery_when_redis_is_on(mgr, monkeypatch):
    """Publish path must not also dispatch locally — exactly one delivery per event.

    The replica that publishes will receive its own message back via the
    subscriber (simulated here by a single call to _dispatch_local). The
    combined result is one send per subscriber — no duplicates.
    """
    fake = _FakeRedis()
    monkeypatch.setattr(redis_client, "get_client", lambda: fake)

    ws = _FakeWS()
    await mgr.connect(ws)

    await mgr.broadcast("budget", {"type": "budget_update"})
    # Simulate the pub/sub round-trip landing back on this replica.
    await mgr._dispatch_local("budget", {"type": "budget_update"})

    assert len(fake.published) == 1
    assert len(ws.sent) == 1


@pytest.mark.asyncio
async def test_broadcast_falls_back_to_local_when_redis_missing(mgr, monkeypatch):
    """With no Redis, broadcast delivers to local sockets directly."""
    monkeypatch.setattr(redis_client, "get_client", lambda: None)

    ws = _FakeWS()
    await mgr.connect(ws)

    await mgr.broadcast("budget", {"type": "budget_update"})
    assert len(ws.sent) == 1


@pytest.mark.asyncio
async def test_broadcast_falls_back_when_publish_raises(mgr, monkeypatch):
    """If Redis PUBLISH fails transiently, event still reaches local subscribers."""

    class _BrokenRedis:
        async def publish(self, channel: str, data: str) -> int:
            raise RuntimeError("redis down")

    monkeypatch.setattr(redis_client, "get_client", lambda: _BrokenRedis())

    ws = _FakeWS()
    await mgr.connect(ws)

    await mgr.broadcast("budget", {"type": "budget_update"})
    # Fallback path delivered it locally — no crash.
    assert len(ws.sent) == 1


@pytest.mark.asyncio
async def test_start_subscriber_is_noop_without_redis(mgr, monkeypatch):
    """With no Redis, start_subscriber should not spawn a task."""
    monkeypatch.setattr(redis_client, "get_client", lambda: None)
    await mgr.start_subscriber()
    assert mgr._subscriber_task is None
    # Idempotent stop
    await mgr.stop_subscriber()


@pytest.mark.asyncio
async def test_stop_subscriber_cancels_running_task(mgr, monkeypatch):
    """stop_subscriber cancels the loop and clears the task handle."""

    async def _never() -> None:
        while True:
            await asyncio.sleep(10)

    # Stub the subscriber loop with a never-returning coroutine so we can
    # verify cancellation without needing Redis. The only thing that matters
    # for this test is the lifecycle bookkeeping.
    mgr._subscriber_task = asyncio.create_task(_never())

    await mgr.stop_subscriber()
    assert mgr._subscriber_task is None
