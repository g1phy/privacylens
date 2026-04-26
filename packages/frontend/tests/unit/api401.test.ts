/**
 * Tests for `lib/api.ts` — specifically the 401 interceptor and the
 * redirect-loop guard.
 *
 * The interceptor is attached at module import time, so we exercise it
 * by feeding a mock adapter to the singleton `api` axios instance and
 * asserting the side effects (localStorage cleared, location.href set).
 *
 * We override `window.location` per-test rather than using jsdom's real
 * navigation (which would error in jsdom and is irrelevant — we only
 * care that the URL the redirect *would* go to is correct).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import api from "../../src/lib/api";
import { TOKEN_STORAGE_KEY } from "../../src/lib/auth";

// ─── Helpers ────────────────────────────────────────────────────────────────

interface FakeLocation {
  pathname: string;
  search: string;
  href: string;
}

function installFakeLocation(pathname: string): FakeLocation {
  const fake: FakeLocation = {
    pathname,
    search: "",
    href: `http://localhost${pathname}`,
  };
  Object.defineProperty(globalThis, "location", {
    value: fake,
    writable: true,
    configurable: true,
  });
  return fake;
}

/**
 * Plug a mock adapter into the shared axios instance for one request.
 * The adapter receives the config and can return either a success
 * response or reject with an axios-shaped error (which is what
 * triggers the response interceptor's error path).
 */
function mockAdapterOnce(handler: (config: unknown) => Promise<unknown>) {
  const original = api.defaults.adapter;
  api.defaults.adapter = handler as unknown as typeof api.defaults.adapter;
  return () => {
    api.defaults.adapter = original;
  };
}

function rejectionWithStatus(status: number, body: unknown) {
  // Axios's error shape — only the bits the interceptor reads.
  return {
    isAxiosError: true,
    response: { status, data: body },
    config: {},
  };
}

const originalLocation = globalThis.location;

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

afterEach(() => {
  // Restore the real (jsdom-provided) location so we don't leak state.
  Object.defineProperty(globalThis, "location", {
    value: originalLocation,
    writable: true,
    configurable: true,
  });
});

// ─── 401 handling ───────────────────────────────────────────────────────────

describe("401 interceptor", () => {
  it("clears the stored token and redirects to /login", async () => {
    const fakeLoc = installFakeLocation("/dashboard");
    localStorage.setItem(TOKEN_STORAGE_KEY, "stale.token.sig");

    const restore = mockAdapterOnce(() =>
      Promise.reject(
        rejectionWithStatus(401, {
          error: "AUTH_INVALID_TOKEN",
          message: "Token expired.",
          details: {},
          request_id: "rq-1",
        }),
      ),
    );

    try {
      await expect(api.get("/v1/anything")).rejects.toMatchObject({
        error: "AUTH_INVALID_TOKEN",
      });
    } finally {
      restore();
    }

    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
    expect(fakeLoc.href).toContain("/login");
    expect(fakeLoc.href).toContain("session_expired");
  });

  it("does NOT redirect when already on /login (loop guard)", async () => {
    const fakeLoc = installFakeLocation("/login");
    fakeLoc.href = "http://localhost/login";
    localStorage.setItem(TOKEN_STORAGE_KEY, "stale.token.sig");

    const restore = mockAdapterOnce(() =>
      Promise.reject(
        rejectionWithStatus(401, {
          error: "INVALID_CREDENTIALS",
          message: "Bad password.",
          details: {},
          request_id: "rq-2",
        }),
      ),
    );

    try {
      await expect(
        api.post("/v1/auth/login", { username: "x", password: "y" }),
      ).rejects.toMatchObject({ error: "INVALID_CREDENTIALS" });
    } finally {
      restore();
    }

    // Token is still cleared — that part isn't conditional on path.
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
    // …but location.href is untouched (no navigate-to-self).
    expect(fakeLoc.href).toBe("http://localhost/login");
  });

  it("does NOT redirect when on a /login subpath", async () => {
    const fakeLoc = installFakeLocation("/login/sso/callback");
    fakeLoc.href = "http://localhost/login/sso/callback";

    const restore = mockAdapterOnce(() =>
      Promise.reject(
        rejectionWithStatus(401, {
          error: "AUTH_INVALID_TOKEN",
          message: "Token expired.",
          details: {},
          request_id: "rq-3",
        }),
      ),
    );

    try {
      await expect(api.get("/v1/anything")).rejects.toBeDefined();
    } finally {
      restore();
    }
    expect(fakeLoc.href).toBe("http://localhost/login/sso/callback");
  });

  it("normalises non-401 errors to ErrorResponse without redirecting", async () => {
    const fakeLoc = installFakeLocation("/dashboard");
    const before = fakeLoc.href;
    localStorage.setItem(TOKEN_STORAGE_KEY, "still.valid.sig");

    const restore = mockAdapterOnce(() =>
      Promise.reject(
        rejectionWithStatus(500, {
          error: "INTERNAL_ERROR",
          message: "Boom.",
          details: {},
          request_id: "rq-4",
        }),
      ),
    );

    try {
      await expect(api.get("/v1/anything")).rejects.toMatchObject({
        error: "INTERNAL_ERROR",
      });
    } finally {
      restore();
    }
    // Token survives — only 401 clears it.
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBe("still.valid.sig");
    expect(fakeLoc.href).toBe(before);
  });

  it("falls back to a synthetic NETWORK_ERROR when the response has no body", async () => {
    installFakeLocation("/dashboard");

    const restore = mockAdapterOnce(() =>
      Promise.reject({ isAxiosError: true, message: "no network" }),
    );

    try {
      await expect(api.get("/v1/anything")).rejects.toMatchObject({
        error: "NETWORK_ERROR",
      });
    } finally {
      restore();
    }
  });
});
