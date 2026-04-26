/**
 * Unit tests for `lib/adminApi.ts`.
 *
 * The adminApi wrappers thin-wrap the shared axios instance — the
 * tests assert that each helper hits the right URL with the right
 * body shape (Phase B contract). End-to-end coverage with a real
 * backend is exercised by the Playwright suite; this file pins the
 * wire format the wizard depends on.
 *
 * uploadDataset is the most subtle one: the multipart Content-Type
 * header must be removed (set to undefined) so axios picks its own
 * boundary, and the onProgress callback must be wired through.
 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import api, * as apiMod from "../../src/lib/api";
import {
  createUser,
  inferDatasetSchema,
  listUsers,
  registerDataset,
  uploadDataset,
} from "../../src/lib/adminApi";

beforeEach(() => {
  vi.restoreAllMocks();
});

// ─── Users ──────────────────────────────────────────────────────────────────

describe("listUsers", () => {
  it("GETs /v1/admin/users and resolves to the response body", async () => {
    const body = { users: [] };
    const spy = vi
      .spyOn(apiMod, "apiGet")
      .mockResolvedValue(body as never);
    const out = await listUsers();
    expect(spy).toHaveBeenCalledWith("/v1/admin/users");
    expect(out).toEqual(body);
  });
});

describe("createUser", () => {
  it("POSTs /v1/admin/users with the username/password/role body", async () => {
    const body = {
      user_id: "u-1",
      username: "alice",
      role: "ANALYST" as const,
      tenant_id: "t-1",
      created_at: "2026-04-25T00:00:00Z",
    };
    const spy = vi
      .spyOn(apiMod, "apiPost")
      .mockResolvedValue(body as never);
    const out = await createUser({
      username: "alice",
      password: "alice-pw",
      role: "ANALYST",
    });
    expect(spy).toHaveBeenCalledWith("/v1/admin/users", {
      username: "alice",
      password: "alice-pw",
      role: "ANALYST",
    });
    expect(out).toEqual(body);
  });

  it("propagates the rejected ErrorResponse from axios (e.g. duplicate_username)", async () => {
    const errBody = {
      error: "duplicate_username",
      message: "username 'alice' is already taken",
      details: { username: "alice" },
      request_id: "rq-1",
    };
    vi.spyOn(apiMod, "apiPost").mockRejectedValue(errBody);
    await expect(
      createUser({
        username: "alice",
        password: "alice-pw",
        role: "ANALYST",
      }),
    ).rejects.toEqual(errBody);
  });
});

// ─── Dataset upload ─────────────────────────────────────────────────────────

describe("uploadDataset", () => {
  it("POSTs multipart form data with Content-Type override", async () => {
    const body = {
      upload_id: "abc",
      filename: "employees.csv",
      size_bytes: 42,
      extension: ".csv",
    };
    const spy = vi
      .spyOn(api, "post")
      .mockResolvedValue(body as unknown as never);
    const file = new File(["a,b\n1,2"], "employees.csv", {
      type: "text/csv",
    });
    const out = await uploadDataset(file);
    expect(spy).toHaveBeenCalledTimes(1);
    const [url, form, opts] = spy.mock.calls[0];
    expect(url).toBe("/v1/admin/datasets/uploads");
    expect(form).toBeInstanceOf(FormData);
    expect((form as FormData).get("file")).toBe(file);
    // The wrapper deliberately blanks Content-Type so axios sets the
    // multipart boundary for us — the wizard breaks if a JSON content
    // type leaks through from the shared instance default.
    expect(
      (opts as { headers: Record<string, unknown> }).headers["Content-Type"],
    ).toBeUndefined();
    expect(out).toEqual(body);
  });

  it("invokes onProgress with a percentage when total is known", async () => {
    const captured: { url: string; opts: any } = { url: "", opts: null };
    vi.spyOn(api, "post").mockImplementation(((
      url: string,
      _form: unknown,
      opts: any,
    ) => {
      captured.url = url;
      captured.opts = opts;
      return Promise.resolve({} as never);
    }) as unknown as typeof api.post);
    const progressEvents: number[] = [];
    await uploadDataset(
      new File(["x"], "a.csv", { type: "text/csv" }),
      (pct) => progressEvents.push(pct),
    );
    // Simulate axios firing the upload progress callback at 50% then 100%.
    captured.opts.onUploadProgress({ loaded: 50, total: 100 });
    captured.opts.onUploadProgress({ loaded: 100, total: 100 });
    expect(progressEvents).toEqual([50, 100]);
  });

  it("does not invoke onProgress when total is unknown (no division)", async () => {
    const captured: { opts: any } = { opts: null };
    vi.spyOn(api, "post").mockImplementation(((
      _url: string,
      _form: unknown,
      opts: any,
    ) => {
      captured.opts = opts;
      return Promise.resolve({} as never);
    }) as unknown as typeof api.post);
    const progressEvents: number[] = [];
    await uploadDataset(
      new File(["x"], "a.csv", { type: "text/csv" }),
      (pct) => progressEvents.push(pct),
    );
    captured.opts.onUploadProgress({ loaded: 100, total: 0 });
    captured.opts.onUploadProgress({ loaded: 100 }); // no total field
    expect(progressEvents).toEqual([]);
  });
});

// ─── Inference ──────────────────────────────────────────────────────────────

describe("inferDatasetSchema", () => {
  it("POSTs /v1/admin/datasets/uploads/{id}/infer with no body", async () => {
    const body = {
      upload_id: "abc",
      row_count: 0,
      columns: [],
      sample_rows: [],
    };
    const spy = vi
      .spyOn(apiMod, "apiPost")
      .mockResolvedValue(body as never);
    const out = await inferDatasetSchema("abc");
    expect(spy).toHaveBeenCalledWith(
      "/v1/admin/datasets/uploads/abc/infer",
    );
    expect(out).toEqual(body);
  });

  it("URL-encodes the upload id (defends against path traversal in the URL)", async () => {
    const spy = vi
      .spyOn(apiMod, "apiPost")
      .mockResolvedValue({} as never);
    await inferDatasetSchema("a/b").catch(() => undefined);
    expect(spy.mock.calls[0][0]).toBe(
      "/v1/admin/datasets/uploads/a%2Fb/infer",
    );
  });
});

// ─── Register ───────────────────────────────────────────────────────────────

describe("registerDataset", () => {
  it("POSTs /v1/admin/datasets with the full RegisterRequest body", async () => {
    const reqBody = {
      upload_id: "abc",
      dataset_id: "wizard_demo",
      display_name: "Wizard Demo",
      description: "",
      table_name: "wizard_demo_view",
      row_count_approx: 5,
      epsilon_budget_total: 1.0,
      min_group_size: 1,
      allowed_aggregations: ["count"],
      columns: [],
      force: false,
    };
    const respBody = {
      dataset_id: "wizard_demo",
      table_name: "wizard_demo_view",
      parquet_path: "data/wizard_demo.parquet",
      row_count: 5,
      audit_event: "dataset_registered",
    };
    const spy = vi
      .spyOn(apiMod, "apiPost")
      .mockResolvedValue(respBody as never);
    const out = await registerDataset(reqBody);
    expect(spy).toHaveBeenCalledWith("/v1/admin/datasets", reqBody);
    expect(out).toEqual(respBody);
  });
});
