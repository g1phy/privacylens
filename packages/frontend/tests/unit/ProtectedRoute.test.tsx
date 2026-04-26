/**
 * Tests for <ProtectedRoute />.
 *
 * The guard is wrapped around the full app's routes in `App.tsx`. We
 * mount a tiny `MemoryRouter` here with two routes — one protected,
 * one public — and assert that:
 *   • without a token, the protected route redirects to /login with the
 *     `?next=` query param preserved
 *   • with a valid token, the protected child renders
 *
 * We use `MemoryRouter` rather than `BrowserRouter` so we can set the
 * initial URL deterministically and inspect the resulting render.
 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, cleanup } from "@testing-library/react";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";
import { ProtectedRoute } from "../../src/components/common/ProtectedRoute";
import { useAuthStore } from "../../src/stores/authStore";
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

const VALID_LOGIN = {
  access_token: makeJwt({
    sub: "u-1",
    tenant_id: "t-1",
    username: "alice",
    role: "ANALYST",
    exp: FUTURE_EXP,
  }),
  token_type: "bearer",
  user_id: "u-1",
  tenant_id: "t-1",
  username: "alice",
  role: "ANALYST" as const,
};

/** Renders the URL of the current location into the DOM so the test
 *  can assert on it. Used as the body of the /login route. */
function LocationProbe() {
  const loc = useLocation();
  return (
    <div data-testid="location">
      {loc.pathname}
      {loc.search}
    </div>
  );
}

function renderAt(initialPath: string) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <Routes>
        <Route path="/login" element={<LocationProbe />} />
        <Route element={<ProtectedRoute />}>
          <Route
            path="/dashboard"
            element={<div data-testid="dashboard">DASHBOARD</div>}
          />
          <Route
            path="/budget"
            element={<div data-testid="budget">BUDGET</div>}
          />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
  // Reset the singleton store to an unauthenticated baseline. The store
  // module is imported once per test process; setState here is the only
  // way to escape the rehydration captured at first import.
  useAuthStore.setState({ token: null, identity: null });
});

// ─── Unauthenticated → redirect ─────────────────────────────────────────────

describe("when unauthenticated", () => {
  it("redirects /dashboard to /login with ?next=/dashboard", () => {
    const { getByTestId, queryByTestId } = renderAt("/dashboard");
    expect(queryByTestId("dashboard")).toBeNull();
    const probe = getByTestId("location");
    expect(probe.textContent).toContain("/login");
    expect(probe.textContent).toContain("next=");
    // The encoded `next` param must round-trip back to /dashboard.
    expect(decodeURIComponent(probe.textContent ?? "")).toContain(
      "/dashboard",
    );
  });

  it("preserves query strings in the ?next= payload", () => {
    const { getByTestId } = renderAt("/budget?range=24h");
    const probe = getByTestId("location");
    const raw = probe.textContent ?? "";
    // The next param is URI-encoded — decode before asserting.
    const match = raw.match(/next=([^&]+)/);
    expect(match).not.toBeNull();
    const decoded = decodeURIComponent(match![1]);
    expect(decoded).toBe("/budget?range=24h");
  });
});

// ─── Authenticated → child renders ──────────────────────────────────────────

describe("when authenticated", () => {
  it("renders the protected child without redirecting", () => {
    useAuthStore.getState().login(VALID_LOGIN);
    const { getByTestId, queryByTestId } = renderAt("/dashboard");
    expect(getByTestId("dashboard").textContent).toBe("DASHBOARD");
    expect(queryByTestId("location")).toBeNull();
  });
});

// ─── Expired token → redirect ───────────────────────────────────────────────

describe("when the in-memory token is expired", () => {
  it("falls back to the unauthenticated path", () => {
    // Force state into a shape the store would never produce on its
    // own (login() rejects expired tokens). This simulates a session
    // that was valid at mount but ticked past expiry while the SPA
    // sat open.
    const expired = makeJwt({
      sub: "u-1",
      tenant_id: "t-1",
      username: "alice",
      role: "ANALYST",
      exp: Math.floor(Date.now() / 1000) - 10,
    });
    localStorage.setItem(TOKEN_STORAGE_KEY, expired);
    useAuthStore.setState({
      token: expired,
      identity: {
        user_id: "u-1",
        tenant_id: "t-1",
        username: "alice",
        role: "ANALYST",
        exp: Math.floor(Date.now() / 1000) - 10,
      },
    });
    const { getByTestId, queryByTestId } = renderAt("/dashboard");
    expect(queryByTestId("dashboard")).toBeNull();
    expect(getByTestId("location").textContent).toContain("/login");
  });
});
