import axios from "axios";
import type { ErrorResponse } from "shared/types";
import { TOKEN_STORAGE_KEY } from "./auth";

/**
 * Axios instance for all PrivacyLens REST calls.
 *
 * Rules:
 * - Request interceptor attaches `Authorization: Bearer <token>` from
 *   `localStorage`. We deliberately read from the storage key directly
 *   (rather than importing the Zustand store) so this module stays
 *   free of React-tree dependencies — it can be used by tests, CLI
 *   shims, and headless scripts that never mount the store.
 * - Response interceptor normalises every error to `ErrorResponse`.
 * - On 401, the interceptor clears the token and redirects the
 *   browser to `/login?reason=session_expired`. A redirect-loop guard
 *   skips the redirect when we're already on `/login`, so a failed
 *   login attempt surfaces the backend error inline rather than
 *   bouncing the user.
 */
const api = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000",
  headers: {
    "Content-Type": "application/json",
  },
});

// ─── Request interceptor — attach JWT ─────────────────────────────────────────

api.interceptors.request.use((config) => {
  let token: string | null = null;
  try {
    token = globalThis.localStorage?.getItem(TOKEN_STORAGE_KEY) ?? null;
  } catch {
    /* storage unavailable — proceed without auth */
  }
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

// ─── Response interceptor — normalise errors + 401 handling ──────────────────

/**
 * `true` when we should redirect to `/login` after a 401. We skip the
 * redirect when the user is already on the login page so a wrong
 * password produces an inline error instead of a navigate-to-self
 * (which would clear the form state mid-typing).
 */
function shouldRedirectOn401(): boolean {
  try {
    const path = globalThis.location?.pathname ?? "";
    return path !== "/login" && !path.startsWith("/login/");
  } catch {
    return false;
  }
}

function clearTokenAndRedirect(): void {
  try {
    globalThis.localStorage?.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    /* ignore */
  }
  if (shouldRedirectOn401()) {
    try {
      // Hard redirect rather than React Router navigate — the axios
      // module has no router context, and a hard redirect also
      // guarantees every in-flight component unmounts cleanly.
      globalThis.location.href = "/login?reason=session_expired";
    } catch {
      /* no window — tests / SSR */
    }
  }
}

api.interceptors.response.use(
  (res) => res.data,
  (err) => {
    const status: number | undefined = err?.response?.status;
    if (status === 401) {
      clearTokenAndRedirect();
    }
    const er: ErrorResponse = err.response?.data ?? {
      error: "NETWORK_ERROR",
      message: "Request failed — check your network connection.",
      details: {},
      request_id: "",
    };
    return Promise.reject(er);
  }
);

export default api;

// Typed wrappers that preserve the Promise<T> return type
// (Axios interceptor strips the AxiosResponse wrapper at runtime)
export function apiGet<T>(url: string): Promise<T> {
  return api.get(url) as unknown as Promise<T>;
}

export function apiPost<T, D = unknown>(url: string, data?: D): Promise<T> {
  return api.post(url, data) as unknown as Promise<T>;
}
