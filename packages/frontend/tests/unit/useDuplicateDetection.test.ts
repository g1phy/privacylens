/**
 * Tests for hooks/useDuplicateDetection.ts
 *
 * The hook is a pure useMemo over two Zustand stores — no React render needed;
 * we can call it directly after wiring the stores.
 *
 * Covers:
 *  - Returns null localWarning with no history
 *  - Returns null when draft is null or invalid
 *  - Returns differencing warning when history has an ungrouped result
 *    and current draft has non-empty predicateSet
 *  - Does NOT return differencing warning when prior result is grouped
 *  - Does NOT return differencing warning when already flagged by server
 *  - Returns averaging warning when the same fingerprint exists in history
 *  - serverFlag: returns most recent attack alert within 5 minutes
 *  - serverFlag: returns null for stale alerts (older than 5 minutes)
 */
import { describe, it, expect, beforeEach } from "vitest";
import { renderHook } from "@testing-library/react";

import { useQueryStore } from "../../src/stores/queryStore";
import { useAlertStore } from "../../src/stores/alertStore";
import { useDuplicateDetection } from "../../src/hooks/useDuplicateDetection";
import type { QueryDraft } from "../../src/types/query-draft";
import type { QueryResultEnvelope, AttackFlag } from "../../../shared/types";

// ─── Helpers ──────────────────────────────────────────────────────────────────

function makeDraft(overrides: Partial<QueryDraft> = {}): QueryDraft {
  return {
    query_id_temp: "draft-1",
    dataset_id: "employees_demo",
    sql: "SELECT COUNT(*) FROM employees WHERE department = 'HR'",
    sensitivity_hints: {},
    epsilon: 1.0,
    mechanism: "auto",
    min_group_size: 5,
    async: false,
    fingerprint: "fp-001",
    isValid: true,
    predicateSet: new Set(["department = 'hr'"]),
    ...overrides,
  };
}

function makeEnvelope(
  queryId: string,
  opts: {
    grouped?: boolean;
    flagged?: boolean;
    attackFlags?: AttackFlag[];
  } = {}
): QueryResultEnvelope {
  const { grouped = false, attackFlags = [] } = opts;
  const scope = { total: 10, consumed: 0.5, remaining: 9.5, reserved: 0 };
  return {
    query_id: queryId,
    status: "completed",
    simulated: false,
    cached: false,
    cache_expires_at: null,
    result: {
      rows: [
        {
          group_key: grouped ? { department: "HR" } : {},
          values: { count: 42 },
          suppressed: false,
          suppression_reason: null,
          noise_level: "low",
        },
      ],
      total_rows: 1,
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
    attack_flags: attackFlags,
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

function makeFlag(type: AttackFlag["type"] = "differencing"): AttackFlag {
  return {
    type,
    severity: "warning",
    description: "test",
    related_query_ids: [],
    mitigation_applied: "noise_injection",
  };
}

beforeEach(() => {
  useQueryStore.setState({ history: [], results: new Map(), progress: new Map(), failed: new Map(), pendingIds: new Set(), activeQuery: null });
  useAlertStore.setState({ budgetWarnings: [], attackAlerts: [] });
});

// ─── localWarning — null cases ────────────────────────────────────────────────

describe("localWarning: null cases", () => {
  it("returns null when draft is null", () => {
    const { result } = renderHook(() => useDuplicateDetection(null));
    expect(result.current.localWarning).toBeNull();
  });

  it("returns null when draft.isValid is false", () => {
    const { result } = renderHook(() =>
      useDuplicateDetection(makeDraft({ isValid: false }))
    );
    expect(result.current.localWarning).toBeNull();
  });

  it("returns null with no history", () => {
    const { result } = renderHook(() => useDuplicateDetection(makeDraft()));
    expect(result.current.localWarning).toBeNull();
  });

  it("returns null when history has only grouped results", () => {
    useQueryStore.setState({
      history: [makeEnvelope("q1", { grouped: true })],
    } as ReturnType<typeof useQueryStore.getState>);
    const { result } = renderHook(() => useDuplicateDetection(makeDraft()));
    expect(result.current.localWarning).toBeNull();
  });
});

// ─── localWarning — differencing ─────────────────────────────────────────────

describe("localWarning: differencing", () => {
  it("warns when history has ungrouped result and draft has predicates", () => {
    useQueryStore.setState({
      history: [makeEnvelope("q1", { grouped: false })],
    } as ReturnType<typeof useQueryStore.getState>);

    const { result } = renderHook(() =>
      useDuplicateDetection(makeDraft({ predicateSet: new Set(["department = 'hr'"]) }))
    );
    expect(result.current.localWarning?.type).toBe("differencing");
    expect(result.current.localWarning?.severity).toBe("warning");
  });

  it("includes the related query_id", () => {
    useQueryStore.setState({
      history: [makeEnvelope("q-ungrouped", { grouped: false })],
    } as ReturnType<typeof useQueryStore.getState>);

    const { result } = renderHook(() => useDuplicateDetection(makeDraft()));
    expect(result.current.localWarning?.related_query_ids).toContain("q-ungrouped");
  });

  it("does NOT warn when draft has empty predicateSet", () => {
    useQueryStore.setState({
      history: [makeEnvelope("q1", { grouped: false })],
    } as ReturnType<typeof useQueryStore.getState>);

    const { result } = renderHook(() =>
      useDuplicateDetection(makeDraft({ predicateSet: new Set() }))
    );
    expect(result.current.localWarning).toBeNull();
  });

  it("skips already-flagged envelopes", () => {
    const flagged = makeEnvelope("q1", {
      grouped: false,
      attackFlags: [makeFlag("differencing")],
    });
    useQueryStore.setState({
      history: [flagged],
    } as ReturnType<typeof useQueryStore.getState>);

    const { result } = renderHook(() => useDuplicateDetection(makeDraft()));
    expect(result.current.localWarning).toBeNull();
  });
});

// ─── localWarning — averaging ─────────────────────────────────────────────────

describe("localWarning: averaging", () => {
  it("warns when same fingerprint appears in history", () => {
    // Fixture isolates the averaging path: use a grouped prior so the
    // differencing heuristic cannot fire. Both conditions (exact fp match
    // AND ungrouped prior) used to stack — averaging is checked first now
    // because it is the higher-confidence signal, but we keep this test
    // hermetic regardless of ordering.
    const envelope = makeEnvelope("fp-repeat", { grouped: true });
    useQueryStore.setState({
      history: [envelope],
    } as ReturnType<typeof useQueryStore.getState>);

    const { result } = renderHook(() =>
      useDuplicateDetection(makeDraft({ fingerprint: "fp-repeat" }))
    );
    expect(result.current.localWarning?.type).toBe("averaging");
    expect(result.current.localWarning?.severity).toBe("info");
  });

  it("does not warn when fingerprint is unique", () => {
    // Grouped prior → differencing cannot fire; unique fingerprint →
    // averaging cannot fire. Both heuristics silent ⇒ null.
    const envelope = makeEnvelope("other-id", { grouped: true });
    useQueryStore.setState({
      history: [envelope],
    } as ReturnType<typeof useQueryStore.getState>);

    const { result } = renderHook(() =>
      useDuplicateDetection(makeDraft({ fingerprint: "fp-unique" }))
    );
    expect(result.current.localWarning).toBeNull();
  });

  it("averaging wins over differencing when both would fire", () => {
    // Regression test for the ordering bug: prior history has an ungrouped
    // result (would trigger differencing) AND the current fingerprint is a
    // repeat (would trigger averaging). Averaging must win because it is
    // the higher-confidence signal.
    useQueryStore.setState({
      history: [makeEnvelope("fp-repeat", { grouped: false })],
    } as ReturnType<typeof useQueryStore.getState>);

    const { result } = renderHook(() =>
      useDuplicateDetection(
        makeDraft({
          fingerprint: "fp-repeat",
          predicateSet: new Set(["department = 'hr'"]),
        })
      )
    );
    expect(result.current.localWarning?.type).toBe("averaging");
  });
});

// ─── serverFlag ───────────────────────────────────────────────────────────────

describe("serverFlag", () => {
  it("returns null when no attack alerts", () => {
    const { result } = renderHook(() => useDuplicateDetection(makeDraft()));
    expect(result.current.serverFlag).toBeNull();
  });

  it("returns most recent flag within 5 minutes", () => {
    const flag = makeFlag("averaging");
    useAlertStore.getState().addAttackFlag(flag, "q1");
    const { result } = renderHook(() => useDuplicateDetection(makeDraft()));
    expect(result.current.serverFlag?.type).toBe("averaging");
  });

  it("returns null for stale alerts (older than 5 minutes)", () => {
    const staleAt = Date.now() - 6 * 60_000;
    useAlertStore.setState({
      attackAlerts: [{ flag: makeFlag(), queryId: "q1", seenAt: staleAt }],
      budgetWarnings: [],
    });
    const { result } = renderHook(() => useDuplicateDetection(makeDraft()));
    expect(result.current.serverFlag).toBeNull();
  });

  it("returns the last of multiple recent alerts", () => {
    const now = Date.now();
    useAlertStore.setState({
      attackAlerts: [
        { flag: makeFlag("differencing"), queryId: "q1", seenAt: now - 1000 },
        { flag: makeFlag("averaging"), queryId: "q2", seenAt: now - 500 },
      ],
      budgetWarnings: [],
    });
    const { result } = renderHook(() => useDuplicateDetection(makeDraft()));
    expect(result.current.serverFlag?.type).toBe("averaging");
  });
});
