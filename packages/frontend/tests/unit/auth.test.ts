/**
 * Unit tests for `lib/auth.ts`.
 *
 * Covers the pure helpers — token storage, JWT decoding (no signature
 * verification), expiry checks, and the `loginRequest` HTTP wrapper.
 *
 * `loginRequest` is exercised through a mocked axios instance: we
 * intercept `api.post` and assert it gets called with the right URL +
 * body shape. End-to-end with a real backend is covered by the
 * Playwright suite — this file is just about the wire contract.
 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import {
  TOKEN_STORAGE_KEY,
  clearAuthToken,
  decodeJwt,
  getAuthToken,
  isTokenExpired,
  loginRequest,
  setAuthToken,
} from "../../src/lib/auth";
import api from "../../src/lib/api";

// ─── Helpers ────────────────────────────────────────────────────────────────

/**
 * Build a JWT-shaped string. We don't sign it — `decodeJwt` doesn't
 * verify signatures by design (the backend remains the only authority).
 * `header` is fixed and `signature` is a stub byte; only the payload
 * matters for the decoder.
 */
function makeJwt(payload: Record<string, unknown>): string {
  const enc = (obj: unknown): string =>
    btoa(JSON.stringify(obj))
      .replace(/=+$/g, "")
      .replace(/\+/g, "-")
      .replace(/\//g, "_");
  const header = enc({ alg: "HS256", typ: "JWT" });
  const body = enc(payload);
  return `${header}.${body}.sig`;
}

const FUTURE_EXP = Math.floor(Date.now() / 1000) + 3600; // +1h
const PAST_EXP = Math.floor(Date.now() / 1000) - 3600; // −1h

const VALID_PAYLOAD = {
  sub: "u-1",
  tenant_id: "t-1",
  username: "alice",
  role: "ANALYST",
  exp: FUTURE_EXP,
};

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

// ─── Token storage ──────────────────────────────────────────────────────────

describe("token storage", () => {
  it("setAuthToken writes to localStorage under the canonical key", () => {
    setAuthToken("hello.world.sig");
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBe("hello.world.sig");
  });

  it("getAuthToken returns the stored token", () => {
    localStorage.setItem(TOKEN_STORAGE_KEY, "abc.def.sig");
    expect(getAuthToken()).toBe("abc.def.sig");
  });

  it("getAuthToken returns null when nothing is stored", () => {
    expect(getAuthToken()).toBeNull();
  });

  it("clearAuthToken removes the key", () => {
    setAuthToken("x.y.z");
    clearAuthToken();
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
  });
});

// ─── decodeJwt ──────────────────────────────────────────────────────────────

describe("decodeJwt", () => {
  it("returns the decoded identity for a well-formed payload", () => {
    const token = makeJwt(VALID_PAYLOAD);
    const decoded = decodeJwt(token);
    expect(decoded).not.toBeNull();
    expect(decoded?.user_id).toBe("u-1");
    expect(decoded?.tenant_id).toBe("t-1");
    expect(decoded?.username).toBe("alice");
    expect(decoded?.role).toBe("ANALYST");
    expect(decoded?.exp).toBe(FUTURE_EXP);
  });

  it("returns null for an empty string", () => {
    expect(decodeJwt("")).toBeNull();
  });

  it("returns null for a single-segment token (no payload)", () => {
    expect(decodeJwt("notajwt")).toBeNull();
  });

  it("returns null when the payload is unparseable JSON", () => {
    // Header + a payload that base64-decodes to garbage.
    const header = btoa(JSON.stringify({ alg: "HS256" })).replace(/=+$/g, "");
    const garbage = btoa("not json at all").replace(/=+$/g, "");
    expect(decodeJwt(`${header}.${garbage}.sig`)).toBeNull();
  });

  it("returns null when a required claim is missing (no role)", () => {
    const token = makeJwt({ ...VALID_PAYLOAD, role: undefined });
    expect(decodeJwt(token)).toBeNull();
  });

  it("returns null when role is not one of the known values", () => {
    const token = makeJwt({ ...VALID_PAYLOAD, role: "SUPERADMIN" });
    expect(decodeJwt(token)).toBeNull();
  });

  it("returns null when exp is missing or non-numeric", () => {
    const t1 = makeJwt({ ...VALID_PAYLOAD, exp: undefined });
    const t2 = makeJwt({ ...VALID_PAYLOAD, exp: "tomorrow" });
    expect(decodeJwt(t1)).toBeNull();
    expect(decodeJwt(t2)).toBeNull();
  });
});

// ─── isTokenExpired ─────────────────────────────────────────────────────────

describe("isTokenExpired", () => {
  it("returns true when identity is null", () => {
    expect(isTokenExpired(null)).toBe(true);
  });

  it("returns false when exp is in the future", () => {
    const decoded = decodeJwt(makeJwt(VALID_PAYLOAD));
    expect(isTokenExpired(decoded)).toBe(false);
  });

  it("returns true when exp is in the past", () => {
    const decoded = decodeJwt(makeJwt({ ...VALID_PAYLOAD, exp: PAST_EXP }));
    expect(isTokenExpired(decoded)).toBe(true);
  });
});

// ─── loginRequest ───────────────────────────────────────────────────────────

describe("loginRequest", () => {
  it("POSTs to /v1/auth/login with the JSON body", async () => {
    // The interceptor strips the AxiosResponse wrapper, so the mocked
    // post resolves to the body directly. We mirror that here.
    const body = {
      access_token: "tok",
      token_type: "bearer",
      user_id: "u-1",
      tenant_id: "t-1",
      username: "alice",
      role: "ANALYST" as const,
    };
    const spy = vi
      .spyOn(api, "post")
      .mockResolvedValue(body as unknown as never);

    const out = await loginRequest("alice", "hunter2");

    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy).toHaveBeenCalledWith("/v1/auth/login", {
      username: "alice",
      password: "hunter2",
    });
    expect(out).toEqual(body);
  });

  it("propagates the rejected ErrorResponse from axios", async () => {
    const errBody = {
      error: "INVALID_CREDENTIALS",
      message: "Bad username or password.",
      details: {},
      request_id: "rq-1",
    };
    vi.spyOn(api, "post").mockRejectedValue(errBody);
    await expect(loginRequest("alice", "wrong")).rejects.toEqual(errBody);
  });
});
