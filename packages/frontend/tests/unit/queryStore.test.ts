/**
 * Tests for queryStore.ts — Part 7 additions:
 *   addToHistory, setProgress, setFailed, setResult
 */
import { describe, it, expect, beforeEach } from "vitest";
import { useQueryStore } from "../../src/stores/queryStore";
import type { QueryResultEnvelope, ErrorResponse } from "../../../shared/types";
import { createDraft } from "../../src/lib/queryDraft";

// ─── Minimal envelope factory ─────────────────────────────────────────────────

function makeEnvelope(queryId: string): QueryResultEnvelope {
  const scope = { total: 10, consumed: 0.5, remaining: 9.5, reserved: 0 };
  return {
    query_id: queryId,
    status: "completed",
    simulated: false,
    cached: false,
    cache_expires_at: null,
    result: {
      rows: [],
      total_rows: 0,
      suppressed_row_count: 0,
      noise_metadata: {
        mechanism: "laplace",
        composition_method: "sequential",
        columns: {},
      },
    },
    privacy_accounting: {
      requested_epsilon: 0.5,
      effective_epsilon: 0.5,
      epsilon_spent: 0.5,
      delta_spent: 0,
      mechanism_used: "laplace",
      composition_method: "sequential",
      from_cache: false,
    },
    budget: {
      global: scope,
      datasets: [],
      budget_exhausted: false,
    },
    attack_flags: [],
    query_metadata: {
      execution_time_ms: 10,
      rows_scanned: 100,
      sensitivity_computed: {},
      query_rewritten: false,
      outlier_records_excluded: 0,
    },
    simulation: null,
  };
}

function makeError(msg = "oops"): ErrorResponse {
  return { error: "query_failed", message: msg, details: {}, request_id: "r1" };
}

beforeEach(() => {
  useQueryStore.setState({
    activeQuery: null,
    results: new Map(),
    history: [],
    pendingIds: new Set(),
    progress: new Map(),
    failed: new Map(),
    draftsById: new Map(),
    restoredDraft: null,
    restoreSeq: 0,
  });
});

// ─── addToHistory ─────────────────────────────────────────────────────────────

describe("addToHistory", () => {
  it("appends envelope to history", () => {
    useQueryStore.getState().addToHistory(makeEnvelope("q1"));
    expect(useQueryStore.getState().history).toHaveLength(1);
    expect(useQueryStore.getState().history[0].query_id).toBe("q1");
  });

  it("preserves insertion order (oldest first)", () => {
    useQueryStore.getState().addToHistory(makeEnvelope("q1"));
    useQueryStore.getState().addToHistory(makeEnvelope("q2"));
    const ids = useQueryStore.getState().history.map((e) => e.query_id);
    expect(ids).toEqual(["q1", "q2"]);
  });

  it("does not deduplicate repeated query IDs", () => {
    useQueryStore.getState().addToHistory(makeEnvelope("q1"));
    useQueryStore.getState().addToHistory(makeEnvelope("q1"));
    expect(useQueryStore.getState().history).toHaveLength(2);
  });
});

// ─── setResult ────────────────────────────────────────────────────────────────

describe("setResult", () => {
  it("stores envelope by query_id", () => {
    const e = makeEnvelope("q-res");
    useQueryStore.getState().setResult("q-res", e);
    expect(useQueryStore.getState().results.get("q-res")).toBe(e);
  });

  it("overwrites previous result for same id", () => {
    useQueryStore.getState().setResult("q1", makeEnvelope("q1"));
    const updated = { ...makeEnvelope("q1"), cached: true };
    useQueryStore.getState().setResult("q1", updated);
    expect(useQueryStore.getState().results.get("q1")!.cached).toBe(true);
  });
});

// ─── setProgress ─────────────────────────────────────────────────────────────

describe("setProgress", () => {
  it("stores progress for a query", () => {
    useQueryStore.getState().setProgress("q1", 50, "running");
    const p = useQueryStore.getState().progress.get("q1");
    expect(p).toBeDefined();
    expect(p!.pct).toBe(50);
    expect(p!.phase).toBe("running");
  });

  it("updates progress when called again", () => {
    useQueryStore.getState().setProgress("q1", 50, "running");
    useQueryStore.getState().setProgress("q1", 100, "post_processing");
    expect(useQueryStore.getState().progress.get("q1")!.pct).toBe(100);
  });

  it("tracks multiple queries independently", () => {
    useQueryStore.getState().setProgress("q1", 25, "queued");
    useQueryStore.getState().setProgress("q2", 75, "noise_injection");
    expect(useQueryStore.getState().progress.get("q1")!.pct).toBe(25);
    expect(useQueryStore.getState().progress.get("q2")!.pct).toBe(75);
  });
});

// ─── setFailed ────────────────────────────────────────────────────────────────

describe("setFailed", () => {
  it("stores error for a query id", () => {
    useQueryStore.getState().setFailed("q1", makeError("budget exceeded"));
    const err = useQueryStore.getState().failed.get("q1");
    expect(err).toBeDefined();
    expect(err!.message).toBe("budget exceeded");
  });

  it("multiple failures are tracked independently", () => {
    useQueryStore.getState().setFailed("q1", makeError("err1"));
    useQueryStore.getState().setFailed("q2", makeError("err2"));
    expect(useQueryStore.getState().failed.size).toBe(2);
  });
});

// ─── setPending / clearPending ────────────────────────────────────────────────

describe("setPending / clearPending", () => {
  it("adds and removes from pendingIds", () => {
    useQueryStore.getState().setPending("draft-1");
    expect(useQueryStore.getState().pendingIds.has("draft-1")).toBe(true);
    useQueryStore.getState().clearPending("draft-1");
    expect(useQueryStore.getState().pendingIds.has("draft-1")).toBe(false);
  });
});

// ─── rememberDraft — §13.1 Reopen plumbing ────────────────────────────────────
//
// The server's QueryResultEnvelope does not carry SQL, so Reopen has to
// consult a session-local map from `query_id → QueryDraft`. Two rules
// matter for the UI:
//   1. Submitting / simulating a draft populates the map by the *real*
//      query_id returned by the backend.
//   2. Audit-sourced entries (loaded cold from /v1/audit) stay out of
//      the map — the UI uses `canReopen()` to decide whether to disable
//      the action.

describe("rememberDraft", () => {
  it("stores a draft under its real query_id", () => {
    const draft = createDraft({ datasetId: "d", sql: "SELECT 1" });
    useQueryStore.getState().rememberDraft("q-real-1", draft);
    const stored = useQueryStore.getState().draftsById.get("q-real-1");
    expect(stored).toBe(draft);
  });

  it("tracks multiple drafts independently", () => {
    const a = createDraft({ datasetId: "d", sql: "SELECT 1" });
    const b = createDraft({ datasetId: "d", sql: "SELECT 2" });
    useQueryStore.getState().rememberDraft("qA", a);
    useQueryStore.getState().rememberDraft("qB", b);
    const map = useQueryStore.getState().draftsById;
    expect(map.size).toBe(2);
    expect(map.get("qA")).toBe(a);
    expect(map.get("qB")).toBe(b);
  });

  it("overwrites when the same id is re-remembered (e.g. retry)", () => {
    const a = createDraft({ datasetId: "d", sql: "SELECT 1" });
    const b = createDraft({ datasetId: "d", sql: "SELECT 2" });
    useQueryStore.getState().rememberDraft("qX", a);
    useQueryStore.getState().rememberDraft("qX", b);
    expect(useQueryStore.getState().draftsById.get("qX")).toBe(b);
  });
});

// ─── reopenDraft — the restoreSeq signal ──────────────────────────────────────
//
// QueryBuilder watches `restoreSeq` to distinguish "user just clicked
// Reopen" from "this same draft is still in state from a prior restore".
// Without the counter, re-selecting the same history entry would be a
// no-op from React's POV.

describe("reopenDraft", () => {
  it("sets activeQuery + restoredDraft and advances restoreSeq", () => {
    const draft = createDraft({ datasetId: "d", sql: "SELECT 1" });
    const before = useQueryStore.getState().restoreSeq;
    useQueryStore.getState().reopenDraft(draft);
    const state = useQueryStore.getState();
    expect(state.activeQuery).toBe(draft);
    expect(state.restoredDraft).toBe(draft);
    expect(state.restoreSeq).toBe(before + 1);
  });

  it("advances restoreSeq on every call, even for the same draft", () => {
    const draft = createDraft({ datasetId: "d", sql: "SELECT 1" });
    useQueryStore.getState().reopenDraft(draft);
    useQueryStore.getState().reopenDraft(draft);
    useQueryStore.getState().reopenDraft(draft);
    expect(useQueryStore.getState().restoreSeq).toBe(3);
  });

  it("does not mutate draftsById (it's just a restore signal, not a remember)", () => {
    const draft = createDraft({ datasetId: "d", sql: "SELECT 1" });
    useQueryStore.getState().reopenDraft(draft);
    expect(useQueryStore.getState().draftsById.size).toBe(0);
  });
});
