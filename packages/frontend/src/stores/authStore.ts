/**
 * authStore — Zustand wrapper around `lib/auth`.
 *
 * Mirrors the pattern of `themeStore`: the pure helpers in `lib/auth`
 * own the storage primitives; this store gives React components
 * something to subscribe to so they re-render on login/logout.
 *
 * Initialization
 * ──────────────
 * The store rehydrates synchronously in the initializer by reading
 * `localStorage` and decoding the JWT payload (no signature
 * verification — the backend remains the only authority). This means
 * `<ProtectedRoute>` can run on the first render with the right
 * answer, no loading flash.
 */
import { create } from "zustand";
import {
  type DecodedIdentity,
  type LoginResponse,
  type Role,
  clearAuthToken,
  decodeJwt,
  getAuthToken,
  isTokenExpired,
  setAuthToken,
} from "../lib/auth";

interface AuthState {
  /** Raw JWT, exactly as the backend returned it. Sent on every request. */
  token: string | null;
  /** Decoded payload (UI use only). */
  identity: DecodedIdentity | null;
  /** Persist a fresh login. Stores the token and updates the in-memory copy. */
  login: (resp: LoginResponse) => void;
  /** Clear local state. Does NOT navigate — callers handle routing. */
  logout: () => void;
  /** `true` iff a non-expired token + decoded identity is present. */
  isAuthenticated: () => boolean;
  /** Convenience for role-gated UI. Returns `true` if the current
   *  identity's role is in the supplied list. */
  hasRole: (...roles: Role[]) => boolean;
}

function rehydrate(): { token: string | null; identity: DecodedIdentity | null } {
  const token = getAuthToken();
  if (!token) return { token: null, identity: null };
  const identity = decodeJwt(token);
  if (!identity || isTokenExpired(identity)) {
    // Bad or expired token: scrub it so we don't keep sending a known-bad
    // header on every request. The user will see the login form and any
    // historical token noise from a prior session is gone.
    clearAuthToken();
    return { token: null, identity: null };
  }
  return { token, identity };
}

export const useAuthStore = create<AuthState>((set, get) => {
  const initial = rehydrate();
  return {
    token: initial.token,
    identity: initial.identity,

    login: (resp) => {
      const identity = decodeJwt(resp.access_token);
      // If the backend hands us a JWT we can't decode, refuse to log
      // in — better to surface a clear error than to half-authenticate
      // and have every subsequent request 401. The login form treats
      // a thrown error here as "unexpected backend response".
      if (!identity || isTokenExpired(identity)) {
        throw new Error(
          "Login response contained a malformed or already-expired token."
        );
      }
      setAuthToken(resp.access_token);
      set({ token: resp.access_token, identity });
    },

    logout: () => {
      clearAuthToken();
      set({ token: null, identity: null });
    },

    isAuthenticated: () => {
      const { token, identity } = get();
      return token !== null && identity !== null && !isTokenExpired(identity);
    },

    hasRole: (...roles) => {
      const id = get().identity;
      if (!id) return false;
      return roles.includes(id.role);
    },
  };
});
