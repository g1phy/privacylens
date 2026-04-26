"""
WebSocket endpoint: GET /v1/ws

Client → Server control messages (JSON):
  {"action": "subscribe",   "channel": "budget"}
  {"action": "subscribe",   "channel": "query:<id>"}
  {"action": "unsubscribe", "channel": "query:<id>"}
  {"action": "ping"}

Server → Client:
  {"type": "pong"}              — heartbeat response
  BudgetUpdateEvent             — on budget channel
  QueryProgressEvent            — on query:<id> channel
  QueryCompletedEvent           — on query:<id> channel
  QueryFailedEvent / Rejected   — on query:<id> channel
  AttackFlagRaisedEvent         — on budget channel

Auth: MVP uses no auth token (single-tenant "anonymous" user).
      A future version would validate a JWT via query param.
"""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter
from starlette.websockets import WebSocket, WebSocketDisconnect

from app.ws.hub import manager

router = APIRouter(tags=["websocket"])
logger = logging.getLogger(__name__)


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await manager.connect(ws)
    logger.info("WS client connected")
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                logger.debug("WS: ignoring non-JSON message")
                continue

            action = msg.get("action")
            if action == "ping":
                await ws.send_text(json.dumps({"type": "pong"}))
            elif action == "subscribe":
                channel = str(msg.get("channel", "")).strip()
                if channel:
                    await manager.subscribe(ws, channel)
                    logger.debug("WS subscribe: %s", channel)
            elif action == "unsubscribe":
                channel = str(msg.get("channel", "")).strip()
                if channel:
                    await manager.unsubscribe(ws, channel)
                    logger.debug("WS unsubscribe: %s", channel)
            else:
                logger.debug("WS: unknown action %r", action)

    except WebSocketDisconnect:
        logger.info("WS client disconnected")
    except Exception as exc:
        logger.warning("WS error: %s", exc)
    finally:
        await manager.disconnect(ws)
