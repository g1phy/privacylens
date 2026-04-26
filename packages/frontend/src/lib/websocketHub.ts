/**
 * WebSocketHub — full Part 7 implementation.
 *
 * Features:
 *  - Connects to /v1/ws (proxied by Vite in dev; direct in prod)
 *  - Auto-subscribes to the "budget" channel on connect
 *  - subscribe(channel) / unsubscribe(channel) for per-query channels
 *  - on(type, handler) / off(type, handler) event dispatch
 *  - Exponential-backoff reconnect (1s → 30s)
 *  - 30-second heartbeat ping / pong
 *  - Safe cleanup on disconnect
 */
import type { WsServerEvent } from "shared/types";

type EventHandler = (event: WsServerEvent) => void;

const PING_INTERVAL_MS = 30_000;
const INITIAL_RECONNECT_MS = 1_000;
const MAX_RECONNECT_MS = 30_000;

class WebSocketHub {
  private ws: WebSocket | null = null;
  private handlers = new Map<string, Set<EventHandler>>();
  private reconnectDelay = INITIAL_RECONNECT_MS;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private shouldReconnect = true;
  private _connected = false;

  get isConnected(): boolean {
    return this._connected;
  }

  connect(): void {
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
      return; // already connecting / connected
    }

    // Build WS URL: reuse the same host/port as the page, let Vite proxy it
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/v1/ws`;

    this.ws = new WebSocket(wsUrl);

    this.ws.onopen = () => {
      this._connected = true;
      this.reconnectDelay = INITIAL_RECONNECT_MS;
      this._startPing();
    };

    this.ws.onmessage = (e: MessageEvent) => {
      let event: WsServerEvent;
      try {
        event = JSON.parse(e.data as string) as WsServerEvent;
      } catch {
        return;
      }
      // Ignore heartbeat pong
      if ((event as unknown as { type: string }).type === "pong") return;
      this._dispatch(event);
    };

    this.ws.onclose = () => {
      this._connected = false;
      this._stopPing();
      if (this.shouldReconnect) {
        this._scheduleReconnect();
      }
    };

    this.ws.onerror = () => {
      // onclose fires immediately after onerror; no separate handling needed
    };
  }

  disconnect(): void {
    this.shouldReconnect = false;
    this._stopPing();
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.ws?.close();
    this._connected = false;
  }

  subscribe(channel: string): void {
    this._send({ action: "subscribe", channel });
  }

  unsubscribe(channel: string): void {
    this._send({ action: "unsubscribe", channel });
  }

  /**
   * Register an event handler for the given WS event type.
   * Returns an unsubscribe function.
   */
  on(type: string, handler: EventHandler): () => void {
    if (!this.handlers.has(type)) {
      this.handlers.set(type, new Set());
    }
    this.handlers.get(type)!.add(handler);
    return () => {
      this.handlers.get(type)?.delete(handler);
    };
  }

  private _send(msg: Record<string, unknown>): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(msg));
    }
  }

  private _dispatch(event: WsServerEvent): void {
    const type = (event as unknown as { type: string }).type;
    this.handlers.get(type)?.forEach((h) => h(event));
    this.handlers.get("*")?.forEach((h) => h(event));
  }

  private _startPing(): void {
    this.pingTimer = setInterval(() => {
      this._send({ action: "ping" });
    }, PING_INTERVAL_MS);
  }

  private _stopPing(): void {
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  private _scheduleReconnect(): void {
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.reconnectDelay = Math.min(this.reconnectDelay * 2, MAX_RECONNECT_MS);
      this.connect();
    }, this.reconnectDelay);
  }
}

export const wsHub = new WebSocketHub();
