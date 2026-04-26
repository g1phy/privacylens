/**
 * Tests for lib/exportResult.ts — §13.1 Reproducible Export + Reopen.
 *
 * The pure helpers are the load-bearing parts: if `buildExportJson`
 * produces a payload that `reconstructDraft` can't round-trip, the whole
 * feature silently breaks.  These tests cover:
 *   - schema tagging + round-trip of draft fields (Gaussian δ, min group
 *     size, sensitivity hints).
 *   - `reconstructDraft` returns null for null / audit-sourced / wrong
 *     schema, and never throws.
 *   - `exportFilename` produces a safe, 8-char-id, YYYY-MM-DD shape.
 *   - `buildCaptionLines` includes the right line set for laplace,
 *     gaussian, simulated, and cached envelopes.
 *   - `canReopen` reflects the draft cache presence.
 *   - `triggerDownload` actually clicks an anchor and revokes the
 *     object URL (spied through jsdom).
 *
 * `drawChartImage` is *not* exercised here — it needs a real
 * `HTMLImageElement` / canvas raster path that jsdom doesn't provide.
 * It's covered end-to-end in the manual verification steps instead.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import type { QueryResultEnvelope } from "../../../shared/types";
import type { QueryDraft } from "../../src/types/query-draft";
import { createDraft } from "../../src/lib/queryDraft";
import {
  EXPORT_SCHEMA,
  buildCaptionLines,
  buildExportJson,
  canReopen,
  exportFilename,
  reconstructDraft,
  triggerDownload,
} from "../../src/lib/exportResult";

// ─── Fixtures ─────────────────────────────────────────────────────────────────

function makeEnvelope(overrides: Partial<QueryResultEnvelope> = {}): QueryResultEnvelope {
  const scope = { total: 10, consumed: 0.5, remaining: 9.5, reserved: 0 };
  return {
    query_id: "b3f2c1a8-5d6e-4f7a-8b9c-0d1e2f3a4b5c",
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
      requested_epsilon: 1,
      effective_epsilon: 1,
      epsilon_spent: 0.75,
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
      execution_time_ms: 1,
      rows_scanned: 0,
      sensitivity_computed: {},
      query_rewritten: false,
      outlier_records_excluded: 0,
    },
    simulation: null,
    ...overrides,
  } as QueryResultEnvelope;
}

const FIXED_NOW = new Date("2026-04-25T12:34:56Z");

// ─── buildExportJson + reconstructDraft ───────────────────────────────────────

describe("buildExportJson", () => {
  it("stamps the schema tag and ISO timestamp", () => {
    const out = buildExportJson(makeEnvelope(), null, FIXED_NOW);
    expect(out.schema).toBe(EXPORT_SCHEMA);
    expect(out.exported_at).toBe("2026-04-25T12:34:56.000Z");
  });

  it("preserves the envelope verbatim (no mutation)", () => {
    const env = makeEnvelope({ cached: true });
    const out = buildExportJson(env, null, FIXED_NOW);
    expect(out.envelope).toBe(env); // same reference — no deep clone needed
  });

  it("draft is null when no draft is supplied (audit-sourced)", () => {
    const out = buildExportJson(makeEnvelope(), null, FIXED_NOW);
    expect(out.draft).toBe(null);
  });

  it("flattens a Gaussian draft with δ through the JSON shape", () => {
    const draft = createDraft({
      datasetId: "ds1",
      sql: "SELECT COUNT(*) FROM t",
      epsilon: 2,
      mechanism: "gaussian",
      delta: 1e-7,
      minGroupSize: 10,
      sensitivityHints: { value: { min: 0, max: 100 } },
    });
    const out = buildExportJson(makeEnvelope(), draft, FIXED_NOW);
    expect(out.draft).not.toBeNull();
    expect(out.draft!.dataset_id).toBe("ds1");
    expect(out.draft!.sql).toBe("SELECT COUNT(*) FROM t");
    expect(out.draft!.mechanism).toBe("gaussian");
    expect(out.draft!.delta).toBe(1e-7);
    expect(out.draft!.min_group_size).toBe(10);
    expect(out.draft!.sensitivity_hints).toEqual({ value: { min: 0, max: 100 } });
  });

  it("normalises a Laplace draft with undefined δ to null in the payload", () => {
    const draft = createDraft({
      datasetId: "ds2",
      sql: "SELECT AVG(x) FROM t",
      epsilon: 1,
      mechanism: "laplace",
    });
    const out = buildExportJson(makeEnvelope(), draft, FIXED_NOW);
    expect(out.draft!.delta).toBe(null);
  });
});

describe("reconstructDraft", () => {
  it("round-trips a Gaussian draft through build → reconstruct", () => {
    const original = createDraft({
      datasetId: "ds1",
      sql: "SELECT COUNT(*) FROM t",
      epsilon: 0.5,
      mechanism: "gaussian",
      delta: 1e-8,
      minGroupSize: 7,
    });
    const payload = buildExportJson(makeEnvelope(), original, FIXED_NOW);
    const restored = reconstructDraft(payload);
    expect(restored).not.toBeNull();
    expect(restored!.dataset_id).toBe("ds1");
    expect(restored!.sql).toBe("SELECT COUNT(*) FROM t");
    expect(restored!.mechanism).toBe("gaussian");
    expect(restored!.delta).toBe(1e-8);
    expect(restored!.min_group_size).toBe(7);
    // Derived fields are recomputed, not copied:
    expect(restored!.isValid).toBe(true);
    expect(restored!.fingerprint).toBeTruthy();
  });

  it("round-trips a Laplace draft without resurrecting a stale δ", () => {
    const original = createDraft({
      datasetId: "ds2",
      sql: "SELECT SUM(x) FROM t",
      epsilon: 1,
      mechanism: "laplace",
    });
    const payload = buildExportJson(makeEnvelope(), original, FIXED_NOW);
    const restored = reconstructDraft(payload);
    expect(restored!.mechanism).toBe("laplace");
    expect(restored!.delta).toBeUndefined();
  });

  it("returns null for null / undefined input (never throws)", () => {
    expect(reconstructDraft(null)).toBe(null);
    expect(reconstructDraft(undefined)).toBe(null);
  });

  it("returns null when the schema tag is unknown", () => {
    const payload = buildExportJson(makeEnvelope(), null, FIXED_NOW);
    const bad = { ...payload, schema: "not.privacylens.v0" as unknown as typeof EXPORT_SCHEMA };
    expect(reconstructDraft(bad)).toBe(null);
  });

  it("returns null for audit-sourced payload (draft === null)", () => {
    const payload = buildExportJson(makeEnvelope(), null, FIXED_NOW);
    expect(reconstructDraft(payload)).toBe(null);
  });
});

// ─── exportFilename ───────────────────────────────────────────────────────────

describe("exportFilename", () => {
  it("uses 8 chars of query_id + YYYY-MM-DD + correct suffix", () => {
    const env = makeEnvelope({ query_id: "b3f2c1a8-xxxxxxxx" });
    expect(exportFilename(env, "json", FIXED_NOW)).toBe(
      "privacylens_b3f2c1a8_2026-04-25.json"
    );
    expect(exportFilename(env, "png", FIXED_NOW)).toBe(
      "privacylens_b3f2c1a8_2026-04-25.png"
    );
  });

  it("strips non-alphanumeric characters from the id prefix", () => {
    const env = makeEnvelope({ query_id: "!@#$%^&*abcdef" });
    const name = exportFilename(env, "json", FIXED_NOW);
    // The 8-char slice ("!@#$%^&*") becomes empty after stripping symbols.
    expect(name).toBe("privacylens__2026-04-25.json");
  });
});

// ─── buildCaptionLines ────────────────────────────────────────────────────────

describe("buildCaptionLines", () => {
  it("live Laplace envelope: 4 lines, no simulated / cached tags", () => {
    const lines = buildCaptionLines(makeEnvelope(), FIXED_NOW);
    expect(lines).toHaveLength(4);
    expect(lines[0]).toBe("PrivacyLens DP result");
    expect(lines[1]).toContain("query_id: b3f2c1a8-");
    expect(lines[2]).toContain("Mechanism: laplace");
    expect(lines[2]).toContain("ε spent: 0.7500");
    expect(lines[3]).toContain("generated: 2026-04-25");
  });

  it("simulated envelope is tagged in the header line", () => {
    const lines = buildCaptionLines(makeEnvelope({ simulated: true }), FIXED_NOW);
    expect(lines[0]).toContain("SIMULATED");
  });

  it("cached envelope is tagged + generated line uses cache_expires_at", () => {
    const lines = buildCaptionLines(
      makeEnvelope({
        cached: true,
        cache_expires_at: "2026-04-25T13:00:00.000Z",
      }),
      FIXED_NOW
    );
    expect(lines[0]).toContain("from cache");
    expect(lines[3]).toBe("generated: 2026-04-25T13:00:00.000Z");
  });

  it("Gaussian envelope surfaces δ in the mechanism line", () => {
    const env = makeEnvelope({
      privacy_accounting: {
        ...makeEnvelope().privacy_accounting,
        mechanism_used: "gaussian",
        delta_spent: 1e-6,
      },
    });
    const lines = buildCaptionLines(env, FIXED_NOW);
    expect(lines[2]).toContain("Gaussian");
    expect(lines[2]).toContain("δ=");
  });
});

// ─── canReopen ────────────────────────────────────────────────────────────────

describe("canReopen", () => {
  it("true when the draft cache has the id", () => {
    const draft = createDraft({ datasetId: "d", sql: "SELECT 1" });
    const drafts = new Map<string, QueryDraft>([["q1", draft]]);
    expect(canReopen("q1", drafts)).toBe(true);
  });

  it("false for audit-sourced ids not in the cache", () => {
    expect(canReopen("q-never-seen", new Map())).toBe(false);
  });
});

// ─── triggerDownload ──────────────────────────────────────────────────────────

describe("triggerDownload", () => {
  // jsdom doesn't implement URL.createObjectURL / revokeObjectURL. We
  // install stubs on the prototype so the spies below have something
  // to replace and `restoreAllMocks` hands them back cleanly.
  let originalCreate: typeof URL.createObjectURL | undefined;
  let originalRevoke: typeof URL.revokeObjectURL | undefined;
  let clickSpy: ReturnType<typeof vi.fn>;
  let createObjectURLMock: ReturnType<typeof vi.fn>;
  let revokeObjectURLMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.useFakeTimers();

    originalCreate = URL.createObjectURL;
    originalRevoke = URL.revokeObjectURL;
    createObjectURLMock = vi.fn().mockReturnValue("blob:fake-url");
    revokeObjectURLMock = vi.fn();
    // `URL` is a frozen-ish global in jsdom; assign via `any` without
    // fighting the lib types.
    (URL as unknown as { createObjectURL: typeof URL.createObjectURL }).createObjectURL =
      createObjectURLMock as unknown as typeof URL.createObjectURL;
    (URL as unknown as { revokeObjectURL: typeof URL.revokeObjectURL }).revokeObjectURL =
      revokeObjectURLMock as unknown as typeof URL.revokeObjectURL;

    clickSpy = vi.fn();
    // Patch every anchor created during this test to intercept .click().
    const origCreate = document.createElement.bind(document);
    vi.spyOn(document, "createElement").mockImplementation((tag: string) => {
      const el = origCreate(tag);
      if (tag === "a") {
        (el as HTMLAnchorElement).click = clickSpy as unknown as HTMLAnchorElement["click"];
      }
      return el;
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    // Restore (or delete) the createObjectURL shims so we don't leak
    // globals into other test files in the same worker.
    if (originalCreate) {
      (URL as unknown as { createObjectURL: typeof URL.createObjectURL }).createObjectURL =
        originalCreate;
    } else {
      delete (URL as unknown as { createObjectURL?: unknown }).createObjectURL;
    }
    if (originalRevoke) {
      (URL as unknown as { revokeObjectURL: typeof URL.revokeObjectURL }).revokeObjectURL =
        originalRevoke;
    } else {
      delete (URL as unknown as { revokeObjectURL?: unknown }).revokeObjectURL;
    }
  });

  it("creates an object URL, clicks an anchor, and revokes on next tick", () => {
    const blob = new Blob(["x"], { type: "application/json" });
    triggerDownload(blob, "out.json");
    expect(createObjectURLMock).toHaveBeenCalledWith(blob);
    expect(clickSpy).toHaveBeenCalledTimes(1);
    // Revoke is deferred to the next tick to let Chrome actually save.
    expect(revokeObjectURLMock).not.toHaveBeenCalled();
    vi.runAllTimers();
    expect(revokeObjectURLMock).toHaveBeenCalledWith("blob:fake-url");
  });

  it("skips createObjectURL when called with a data URL string", () => {
    triggerDownload("data:application/json,xx", "out.json");
    expect(createObjectURLMock).not.toHaveBeenCalled();
    expect(clickSpy).toHaveBeenCalledTimes(1);
    vi.runAllTimers();
    expect(revokeObjectURLMock).not.toHaveBeenCalled();
  });
});
