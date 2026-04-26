/**
 * Auth library — pure helpers for the JWT lifecycle.
 *
 * The Zustand `authStore` wraps these for components that need to
 * re-render on login/logout. Token storage is centralised here so the
 * axios interceptor (`lib/api.ts`) and the store both read from a
 * single key.
 *
 * **No signature verification** happens client-side. We decode the JWT
 * payload only to surface `username` / `role` / `exp` in the UI; the
 * backend remains the only authority on whether a token is valid.
 */
import api from "./api";

export const TOKEN_STORAGE_KEY = "privacylens_token";

/** Roles defined by the backend. Mirrors `app.core.roles`. */
export type Role = "ADMIN" | "ANALYST" | "AUDITOR";

/** Wire shape returned by `POST /v1/auth/login`. Matches `LoginResponse`
 *  in `app/api/auth.py` exactly — keep these in lockstep. */
export interface LoginResponse {
  access_token: string;
  token_type: string;
  user_id: string;
  tenant_id: string;
  username: string;
  role: Role;
}

/** Payload we extract from a decoded JWT for UI use. */
export interface DecodedIdentity {
  user_id: string;
  tenant_id: string;
  username: string;
  role: Role;
  /** Unix seconds when the token expires. */
  exp: number;
}

// ─── Token storage ───────────────────────────────────────────────────────────

export function setAuthToken(token: string): void {
  try {
    globalThis.localStorage?.setItem(TOKEN_STORAGE_KEY, token);
  } catch {
    /* storage unavailable (Safari private mode) — keep in-memory only */
  }
}

export function getAuthToken(): string | null {
  try {
    return globalThis.localStorage?.getItem(TOKEN_STORAGE_KEY) ?? null;
  } catch {
    return null;
  }
}

export function clearAuthToken(): void {
  try {
    globalThis.localStorage?.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    /* ignore */
  }
}

// ─── JWT decoding (NO signature verification) ────────────────────────────────

/** Base64URL → JSON. Returns null on any failure. */
function base64UrlDecode(seg: string): string | null {
  try {
    const padded = seg + "=".repeat((4 - (seg.length % 4)) % 4);
    const b64 = padded.replace(/-/g, "+").replace(/_/g, "/");
    if (typeof globalThis.atob !== "function") return null;
    return decodeURIComponent(
      Array.prototype.map
        .call(globalThis.atob(b64), (c: string) => {
          const code = c.charCodeAt(0).toString(16).padStart(2, "0");
          return "%" + code;
        })
        .join("")
    );
  } catch {
    return null;
  }
}

function isRole(v: unknown): v is Role {
  return v === "ADMIN" || v === "ANALYST" || v === "AUDITOR";
}

/**
 * Decode a JWT *payload* without verifying the signature. Used purely
 * to drive the UI (display name, role badge, expiry check). A token
 * that decodes but is invalid on the wire will be rejected by the
 * backend on the next request — the 401 interceptor then clears it.
 *
 * Returns `null` for any malformed or expired-shape token. Expiry
 * itself is checked separately by `isTokenExpired` so callers can
 * distinguish "bad token" from "expired token".
 */
export function decodeJwt(token: string): DecodedIdentity | null {
  if (!token || typeof token !== "string") return null;
  const parts = token.split(".");
  if (parts.length < 2) return null;
  const json = base64UrlDecode(parts[1]);
  if (!json) return null;
  let payload: Record<string, unknown>;
  try {
    payload = JSON.parse(json);
  } catch {
    return null;
  }
  const exp = typeof payload.exp === "number" ? payload.exp : NaN;
  const user_id = typeof payload.sub === "string" ? payload.sub : "";
  const tenant_id =
    typeof payload.tenant_id === "string" ? payload.tenant_id : "";
  const username =
    typeof payload.username === "string" ? payload.username : "";
  const role = isRole(payload.role) ? payload.role : null;
  if (!user_id || !tenant_id || !username || !role || !Number.isFinite(exp)) {
    return null;
  }
  return { user_id, tenant_id, username, role, exp };
}

/** True if `exp` is in the past (or missing). */
export function isTokenExpired(identity: DecodedIdentity | null): boolean {
  if (!identity) return true;
  const nowSec = Math.floor(Date.now() / 1000);
  return identity.exp <= nowSec;
}

// ─── Network call ────────────────────────────────────────────────────────────

/**
 * Exchange username + password for a JWT. Posts JSON to
 * `POST /v1/auth/login` matching the backend's `LoginRequest` Pydantic
 * model exactly. Throws the normalised `ErrorResponse` on failure
 * (bubbled by the axios response interceptor).
 *
 * Returns the parsed `LoginResponse` so callers can decide what to do
 * with the token (the `authStore.login` helper persists it).
 */
export async function loginRequest(
  username: string,
  password: string
): Promise<LoginResponse> {
  // The axios response interceptor unwraps `res.data`, so the
  // returned promise resolves to the response body directly.
  const data = (await api.post("/v1/auth/login", {
    username,
    password,
  })) as unknown as LoginResponse;
  return data;
}
