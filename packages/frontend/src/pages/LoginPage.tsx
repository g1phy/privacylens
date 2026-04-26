/**
 * LoginPage — Phase A real login form.
 *
 * Posts username + password to `POST /v1/auth/login`, persists the
 * returned JWT via `useAuthStore.login`, and navigates to either the
 * `?next=` path the user was originally trying to reach or to
 * `/dashboard`.
 *
 * Errors from the backend's normalised `ErrorResponse` envelope are
 * rendered inline (red banner, `role="alert"`) — we deliberately do
 * NOT toast, because the user is already looking at the form.
 */
import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import type { ErrorResponse } from "shared/types";
import { useAuthStore } from "../stores/authStore";
import { loginRequest } from "../lib/auth";

function isErrorResponse(v: unknown): v is ErrorResponse {
  return (
    typeof v === "object" &&
    v !== null &&
    "message" in v &&
    typeof (v as Record<string, unknown>).message === "string"
  );
}

export function LoginPage() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const login = useAuthStore((s) => s.login);
  const isAuthed = useAuthStore((s) => s.isAuthenticated());

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  // If a logged-in user lands on /login (e.g. via the back button),
  // bounce them through to the next path so they're not trapped on the
  // login form. This also covers the post-login redirect implicitly.
  useEffect(() => {
    if (isAuthed) {
      const next = params.get("next") || "/dashboard";
      navigate(next, { replace: true });
    }
  }, [isAuthed, navigate, params]);

  const reason = params.get("reason");

  async function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setErrorMessage(null);
    setSubmitting(true);
    try {
      const resp = await loginRequest(username.trim(), password);
      login(resp);
      const next = params.get("next") || "/dashboard";
      navigate(next, { replace: true });
    } catch (err) {
      // Axios response interceptor rejects with the parsed
      // `ErrorResponse`. Anything else is unexpected — show a
      // generic message to avoid leaking internals.
      if (isErrorResponse(err)) {
        setErrorMessage(err.message);
      } else if (err instanceof Error) {
        setErrorMessage(err.message);
      } else {
        setErrorMessage("Login failed — please try again.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      className="min-h-screen bg-gray-50 flex items-center justify-center px-4"
      data-testid="login-page"
    >
      <div className="w-full max-w-sm">
        <div className="text-center mb-6">
          <h1 className="text-lg font-semibold text-gray-900 tracking-tight">
            PrivacyLens
          </h1>
          <p className="text-xs text-gray-500 mt-1">
            Sign in to your tenant to continue.
          </p>
        </div>

        {reason === "session_expired" && !errorMessage && (
          <div
            className="mb-4 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800"
            data-testid="login-session-expired"
          >
            Your session expired. Please sign in again.
          </div>
        )}

        <form
          onSubmit={onSubmit}
          className="bg-white border border-gray-200 rounded-lg shadow-sm p-5 space-y-4"
        >
          <div>
            <label
              htmlFor="login-username"
              className="block text-xs font-medium text-gray-700 mb-1"
            >
              Username
            </label>
            <input
              id="login-username"
              data-testid="login-username"
              type="text"
              autoComplete="username"
              required
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              disabled={submitting}
              className="block w-full rounded-md border border-gray-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
            />
          </div>

          <div>
            <label
              htmlFor="login-password"
              className="block text-xs font-medium text-gray-700 mb-1"
            >
              Password
            </label>
            <input
              id="login-password"
              data-testid="login-password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              disabled={submitting}
              className="block w-full rounded-md border border-gray-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
            />
          </div>

          {errorMessage && (
            <div
              role="alert"
              data-testid="login-error"
              className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
            >
              {errorMessage}
            </div>
          )}

          <button
            type="submit"
            data-testid="login-submit"
            disabled={submitting || !username || !password}
            className="w-full inline-flex justify-center items-center rounded-md bg-blue-600 px-3 py-2 text-sm font-medium text-white shadow-sm hover:bg-blue-700 disabled:bg-blue-300 disabled:cursor-not-allowed transition-colors"
          >
            {submitting ? "Signing in…" : "Sign in"}
          </button>
        </form>

        <p className="text-[11px] text-gray-400 text-center mt-4 leading-relaxed">
          Demo accounts (local dev): <span className="font-mono">admin@demo.local</span>,{" "}
          <span className="font-mono">analyst@demo.local</span>,{" "}
          <span className="font-mono">auditor@demo.local</span> — password{" "}
          <span className="font-mono">demo</span>.
        </p>
      </div>
    </div>
  );
}
