/**
 * Mechanism + δ propagation tests for lib/queryDraft.ts.
 *
 * Contract (enforced by the backend's PrivacyOptions validator):
 *   - Laplace / auto MUST NOT include δ in the payload.
 *   - Gaussian MUST include δ > 0 in the payload.
 *   - Fingerprint must change when mechanism changes (so TanStack doesn't
 *     serve a Laplace preview against a Gaussian draft).
 */
import { describe, it, expect } from "vitest";
import {
  buildQueryPayload,
  createDraft,
  DEFAULT_GAUSSIAN_DELTA,
  fingerprintDraft,
  updateDraft,
} from "../../src/lib/queryDraft";

const DEMO = {
  datasetId: "employees_demo",
  sql: "SELECT department, COUNT(*) FROM employees_demo GROUP BY department",
};

describe("createDraft — mechanism defaults", () => {
  it("defaults to auto with no delta", () => {
    const d = createDraft(DEMO);
    expect(d.mechanism).toBe("auto");
    expect(d.delta).toBeUndefined();
  });

  it("explicit laplace stays laplace, delta stripped", () => {
    const d = createDraft({ ...DEMO, mechanism: "laplace", delta: 1e-6 });
    expect(d.mechanism).toBe("laplace");
    expect(d.delta).toBeUndefined();
  });

  it("gaussian without explicit delta → uses DEFAULT_GAUSSIAN_DELTA", () => {
    const d = createDraft({ ...DEMO, mechanism: "gaussian" });
    expect(d.mechanism).toBe("gaussian");
    expect(d.delta).toBe(DEFAULT_GAUSSIAN_DELTA);
  });

  it("gaussian with explicit delta keeps it", () => {
    const d = createDraft({ ...DEMO, mechanism: "gaussian", delta: 1e-7 });
    expect(d.delta).toBe(1e-7);
  });
});

describe("updateDraft — mechanism transitions strip/populate delta", () => {
  it("auto → gaussian populates the default delta", () => {
    const d0 = createDraft(DEMO);
    const d1 = updateDraft(d0, { mechanism: "gaussian" });
    expect(d1.mechanism).toBe("gaussian");
    expect(d1.delta).toBe(DEFAULT_GAUSSIAN_DELTA);
  });

  it("gaussian → laplace strips delta", () => {
    const d0 = createDraft({ ...DEMO, mechanism: "gaussian", delta: 1e-6 });
    const d1 = updateDraft(d0, { mechanism: "laplace" });
    expect(d1.mechanism).toBe("laplace");
    expect(d1.delta).toBeUndefined();
  });

  it("gaussian → auto strips delta", () => {
    const d0 = createDraft({ ...DEMO, mechanism: "gaussian" });
    const d1 = updateDraft(d0, { mechanism: "auto" });
    expect(d1.delta).toBeUndefined();
  });

  it("updating delta while gaussian keeps the new value", () => {
    const d0 = createDraft({ ...DEMO, mechanism: "gaussian" });
    const d1 = updateDraft(d0, { delta: 5e-7 });
    expect(d1.delta).toBe(5e-7);
  });

  it("changing epsilon preserves mechanism + delta", () => {
    const d0 = createDraft({ ...DEMO, mechanism: "gaussian", delta: 2e-6 });
    const d1 = updateDraft(d0, { epsilon: 2.0 });
    expect(d1.mechanism).toBe("gaussian");
    expect(d1.delta).toBe(2e-6);
  });
});

describe("fingerprintDraft — mechanism is part of the key", () => {
  it("different mechanisms produce different fingerprints", () => {
    const fp1 = fingerprintDraft(DEMO.datasetId, DEMO.sql, 1.0, "laplace");
    const fp2 = fingerprintDraft(DEMO.datasetId, DEMO.sql, 1.0, "gaussian");
    expect(fp1).not.toBe(fp2);
  });

  it("same mechanism + same inputs → stable fingerprint", () => {
    const fp1 = fingerprintDraft(DEMO.datasetId, DEMO.sql, 1.0, "gaussian");
    const fp2 = fingerprintDraft(DEMO.datasetId, DEMO.sql, 1.0, "gaussian");
    expect(fp1).toBe(fp2);
  });

  it("mechanism defaults to 'auto' when omitted (back-compat)", () => {
    const fpImplicit = fingerprintDraft(DEMO.datasetId, DEMO.sql, 1.0);
    const fpExplicit = fingerprintDraft(DEMO.datasetId, DEMO.sql, 1.0, "auto");
    expect(fpImplicit).toBe(fpExplicit);
  });

  it("draft.fingerprint varies when the user toggles mechanism", () => {
    const d0 = createDraft({ ...DEMO, mechanism: "laplace" });
    const d1 = updateDraft(d0, { mechanism: "gaussian" });
    expect(d0.fingerprint).not.toBe(d1.fingerprint);
  });
});

describe("buildQueryPayload — wire contract with backend", () => {
  it("auto: payload has no delta field", () => {
    const d = createDraft(DEMO);
    const p = buildQueryPayload(d);
    expect(p.privacy.mechanism).toBe("auto");
    expect("delta" in p.privacy).toBe(false);
  });

  it("laplace: payload has no delta field even if draft once had one", () => {
    const d0 = createDraft({ ...DEMO, mechanism: "gaussian", delta: 1e-6 });
    const d1 = updateDraft(d0, { mechanism: "laplace" });
    const p = buildQueryPayload(d1);
    expect(p.privacy.mechanism).toBe("laplace");
    expect("delta" in p.privacy).toBe(false);
  });

  it("gaussian: payload includes delta", () => {
    const d = createDraft({ ...DEMO, mechanism: "gaussian", delta: 2e-6 });
    const p = buildQueryPayload(d);
    expect(p.privacy.mechanism).toBe("gaussian");
    expect(p.privacy.delta).toBe(2e-6);
  });

  it("gaussian default delta is carried through to the payload", () => {
    const d = createDraft({ ...DEMO, mechanism: "gaussian" });
    const p = buildQueryPayload(d);
    expect(p.privacy.delta).toBe(DEFAULT_GAUSSIAN_DELTA);
  });

  it("existing Laplace flow remains unchanged (backward compat)", () => {
    // No test ever passed a mechanism; this should still produce a valid
    // Laplace-style payload with no delta.
    const d = createDraft(DEMO);
    const p = buildQueryPayload(d);
    expect(p.dataset_id).toBe(DEMO.datasetId);
    expect(p.privacy.epsilon).toBe(1.0);
    expect(p.privacy.mechanism).toBe("auto");
    expect(p.query.type).toBe("aggregation");
    expect(p.query.sql).toBe(DEMO.sql);
    expect(p.options.async).toBe(false);
    expect(p.options.min_group_size).toBe(5);
  });
});
