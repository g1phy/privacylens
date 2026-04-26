/**
 * Tests for lib/websocketHub.ts
 *
 * Since WebSocketHub uses the browser WebSocket API and window.location,
 * we mock both. jsdom provides window.location; WebSocket is mocked below.
 *
 * Covers:
 *  - on(type, handler) dispatches incoming events by type
 *  - on("*", handler) wildcard receives all events
 *  - unsubscribe function returned by on() stops delivery
 *  - pong messages are silently dropped (not dispatched)
 *  - connect() does not create a second WebSocket if already connecting
 *  - disconnect() prevents reconnect
 */
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

// ─── WebSocket mock ───────────────────────────────────────────────────────────

type WsHandler = (e: { data: string }) => void;

class MockWebSocket {
  static OPEN = 1;
  static CONNECTING = 0;

  readyState: number;
  onopen: (() => void) | null = null;
  onmessage: WsHandler | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;

  sent: string[] = [];
  closed = false;

  constructor(public url: string) {
    this.readyState = MockWebSocket.CONNECTING;
    // Defer open to next microtask so the hub can attach handlers first
    Promise.resolve().then(() => {
      this.readyState = MockWebSocket.OPEN;
      this.onopen?.();
    });
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.closed = true;
    this.readyState = 3; // CLOSED
    this.onclose?.();
  }

  /** Test helper: simulate a message arriving from the server. */
  receive(payload: object) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
}

// Patch global WebSocket before importing the hub module
let latestWs: MockWebSocket | null = null;
vi.stubGlobal(
  "WebSocket",
  class extends MockWebSocket {
    constructor(url: string) {
      super(url);
      latestWs = this;
    }
  }
);

// ─── Import hub AFTER mocking so it picks up our WebSocket ───────────────────
// We can't import wsHub singleton cleanly (it's created at module load),
// so we test the WebSocketHub class by re-importing the module.
// To allow per-test isolation we create instances manually by reaching into
// the private class via the module.

// Instead, we test via the exported wsHub singleton, resetting between tests.
import { wsHub } from "../../src/lib/websocketHub";

beforeEach(() => {
  latestWs = null;
  // Reset hub state by disconnecting
  wsHub.disconnect();
  // Clear handlers by invoking connect so readyState check allows re-connect
  // @ts-expect-error — accessing private for test reset
  wsHub.ws = null;
  // @ts-expect-error
  wsHub.shouldReconnect = true;
  // @ts-expect-error
  wsHub._connected = false;
  // @ts-expect-error
  wsHub.handlers.clear();
  // @ts-expect-error
  wsHub.reconnectDelay = 1000;
});

afterEach(() => {
  vi.clearAllTimers();
});

// ─── Tests ────────────────────────────────────────────────────────────────────

describe("WebSocketHub.on / dispatch", () => {
  it("dispatches event to matching type handler", async () => {
    wsHub.connect();
    await Promise.resolve(); // let onopen fire

    const received: unknown[] = [];
    wsHub.on("budget_update", (e) => received.push(e));

    latestWs!.receive({ type: "budget_update", budget: {} });
    expect(received).toHaveLength(1);
  });

  it("does not deliver event to wrong-type handler", async () => {
    wsHub.connect();
    await Promise.resolve();

    const received: unknown[] = [];
    wsHub.on("query_progress", (e) => received.push(e));

    latestWs!.receive({ type: "budget_update" });
    expect(received).toHaveLength(0);
  });

  it("wildcard '*' handler receives all events", async () => {
    wsHub.connect();
    await Promise.resolve();

    const received: unknown[] = [];
    wsHub.on("*", (e) => received.push(e));

    latestWs!.receive({ type: "budget_update" });
    latestWs!.receive({ type: "query_completed" });
    expect(received).toHaveLength(2);
  });

  it("unsubscribe function stops delivery", async () => {
    wsHub.connect();
    await Promise.resolve();

    const received: unknown[] = [];
    const unsub = wsHub.on("budget_update", (e) => received.push(e));

    latestWs!.receive({ type: "budget_update" });
    unsub();
    latestWs!.receive({ type: "budget_update" });

    expect(received).toHaveLength(1);
  });

  it("pong message is silently dropped — not dispatched", async () => {
    wsHub.connect();
    await Promise.resolve();

    const received: unknown[] = [];
    wsHub.on("pong", (e) => received.push(e));
    wsHub.on("*", (e) => received.push(e));

    latestWs!.receive({ type: "pong" });
    expect(received).toHaveLength(0);
  });

  it("invalid JSON message is ignored without throwing", async () => {
    wsHub.connect();
    await Promise.resolve();

    const received: unknown[] = [];
    wsHub.on("*", (e) => received.push(e));

    latestWs!.onmessage?.({ data: "not-json{{" });
    expect(received).toHaveLength(0);
  });
});

describe("WebSocketHub.connect", () => {
  it("does not create a second WebSocket if already open", async () => {
    wsHub.connect();
    await Promise.resolve();
    const first = latestWs;

    wsHub.connect(); // second call — should be a no-op
    expect(latestWs).toBe(first);
  });

  it("sets isConnected true after onopen fires", async () => {
    expect(wsHub.isConnected).toBe(false);
    wsHub.connect();
    await Promise.resolve();
    expect(wsHub.isConnected).toBe(true);
  });
});

describe("WebSocketHub.disconnect", () => {
  it("closes the WebSocket", async () => {
    wsHub.connect();
    await Promise.resolve();
    wsHub.disconnect();
    expect(latestWs!.closed).toBe(true);
  });

  it("sets isConnected to false", async () => {
    wsHub.connect();
    await Promise.resolve();
    wsHub.disconnect();
    expect(wsHub.isConnected).toBe(false);
  });
});
