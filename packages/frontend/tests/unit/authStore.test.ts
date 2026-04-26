/**
 * Tests for `stores/authStore`.
 *
 * The store is a thin Zustand wrapper over the helpers in `lib/auth`.
 * We verify:
 *   • rehydration reads localStorage on construction
 *   • bad / expired tokens are scrubbed during rehydration
 *   • `login` validates the token before persisting
 *   • `logout` clears both in-memory and on-disk state
 *   • `isAuthenticated` and `hasRole` reflect the current identity
 *
 * Because the store rehydrates inside its `create()` initializer, we
 * use Vitest's `vi.resetModules()` + dynamic `import()` to reload the
 * module after seeding `localStorage` — that's the only way to test
 * the rehydration path itself rather than the post-construction state.
 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import { TOKEN_STORAGE_KEY } from "../../src/lib/auth";

// ─── Helpers ────────────────────────────────────────────────────────────────

function makeJwt(payload: Record<string, unknown>): string {
  const enc = (obj: unknown): string =>
    btoa(JSON.stringify(obj))
      .replace(/=+$/g, "")
      .replace(/\+/g, "-")
      .replace(/\//g, "_");
  return `${enc({ alg: "HS256", typ: "JWT" })}.${enc(payload)}.sig`;
}

const FUTURE_EXP = Math.floor(Date.now() / 1000) + 3600;
const PAST_EXP = Math.floor(Date.now() / 1000) - 3600;

const VALID_PAYLOAD = {
  sub: "u-1",
  tenant_id: "t-1",
  username: "alice",
  role: "ANALYST",
  exp: FUTURE_EXP,
};

const VALID_TOKEN = makeJwt(VALID_PAYLOAD);

const VALID_LOGIN_RESPONSE = {
  access_token: VALID_TOKEN,
  token_type: "bearer",
  user_id: "u-1",
  tenant_id: "t-1",
  username: "alice",
  role: "ANALYST" as const,
};

/** Re-import the store after seeding storage so the initializer runs fresh. */
async function freshStore(): Promise<typeof import("../../src/stores/authStore").useAuthStore> {
  vi.resetModules();
  const mod = await import("../../src/stores/authStore");
  return mod.useAuthStore;
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

// ─── Rehydration ────────────────────────────────────────────────────────────

describe("rehydration", () => {
  it("starts unauthenticated when no token is stored", async () => {
    const useAuthStore = await freshStore();
    const s = useAuthStore.getState();
    expect(s.token).toBeNull();
    expect(s.identity).toBeNull();
    expect(s.isAuthenticated()).toBe(false);
  });

  it("rehydrates a valid token from localStorage on first import", async () => {
    localStorage.setItem(TOKEN_STORAGE_KEY, VALID_TOKEN);
    const useAuthStore = await freshStore();
    const s = useAuthStore.getState();
    expect(s.token).toBe(VALID_TOKEN);
    expect(s.identity?.username).toBe("alice");
    expect(s.isAuthenticated()).toBe(true);
  });

  it("scrubs an expired token during rehydration", async () => {
    const expired = makeJwt({ ...VALID_PAYLOAD, exp: PAST_EXP });
    localStorage.setItem(TOKEN_STORAGE_KEY, expired);
    const useAuthStore = await freshStore();
    const s = useAuthStore.getState();
    expect(s.token).toBeNull();
    expect(s.identity).toBeNull();
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
  });

  it("scrubs a malformed token during rehydration", async () => {
    localStorage.setItem(TOKEN_STORAGE_KEY, "not.a.jwt");
    const useAuthStore = await freshStore();
    expect(useAuthStore.getState().token).toBeNull();
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
  });
});

// ─── login() ────────────────────────────────────────────────────────────────

describe("login", () => {
  it("persists the token + decoded identity", async () => {
    const useAuthStore = await freshStore();
    useAuthStore.getState().login(VALID_LOGIN_RESPONSE);
    const s = useAuthStore.getState();
    expect(s.token).toBe(VALID_TOKEN);
    expect(s.identity?.role).toBe("ANALYST");
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBe(VALID_TOKEN);
    expect(s.isAuthenticated()).toBe(true);
  });

  it("throws when the response token is malformed (won't half-authenticate)", async () => {
    const useAuthStore = await freshStore();
    expect(() =>
      useAuthStore.getState().login({
        ...VALID_LOGIN_RESPONSE,
        access_token: "garbage",
      }),
    ).toThrow();
    // State must remain clean.
    expect(useAuthStore.getState().token).toBeNull();
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
  });

  it("throws when the response token is already expired", async () => {
    const useAuthStore = await freshStore();
    const expiredToken = makeJwt({ ...VALID_PAYLOAD, exp: PAST_EXP });
    expect(() =>
      useAuthStore.getState().login({
        ...VALID_LOGIN_RESPONSE,
        access_token: expiredToken,
      }),
    ).toThrow();
    expect(useAuthStore.getState().token).toBeNull();
  });
});

// ─── logout() ───────────────────────────────────────────────────────────────

describe("logout", () => {
  it("clears in-memory state and localStorage", async () => {
    const useAuthStore = await freshStore();
    useAuthStore.getState().login(VALID_LOGIN_RESPONSE);
    useAuthStore.getState().logout();
    const s = useAuthStore.getState();
    expect(s.token).toBeNull();
    expect(s.identity).toBeNull();
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
    expect(s.isAuthenticated()).toBe(false);
  });
});

// ─── hasRole() ──────────────────────────────────────────────────────────────

describe("hasRole", () => {
  it("returns false when unauthenticated", async () => {
    const useAuthStore = await freshStore();
    expect(useAuthStore.getState().hasRole("ANALYST")).toBe(false);
  });

  it("returns true when the current role matches", async () => {
    const useAuthStore = await freshStore();
    useAuthStore.getState().login(VALID_LOGIN_RESPONSE);
    expect(useAuthStore.getState().hasRole("ANALYST")).toBe(true);
    expect(useAuthStore.getState().hasRole("ADMIN", "ANALYST")).toBe(true);
  });

  it("returns false when the current role isn't in the list", async () => {
    const useAuthStore = await freshStore();
    useAuthStore.getState().login(VALID_LOGIN_RESPONSE);
    expect(useAuthStore.getState().hasRole("ADMIN")).toBe(false);
    expect(useAuthStore.getState().hasRole("ADMIN", "AUDITOR")).toBe(false);
  });
});
