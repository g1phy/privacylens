/**
 * Tests for <AdminOnlyRoute />.
 *
 * The guard sits *under* <ProtectedRoute> in App.tsx, so by the time
 * it runs the user is already authenticated. Its only job is to
 * filter on role: ADMIN passes through, everyone else gets redirected
 * to /dashboard (NOT /login — they're already authenticated, just
 * lacking the role).
 *
 * MemoryRouter is used so the initial URL is deterministic and the
 * redirect target is observable in the rendered DOM.
 */
import { describe, it, expect, beforeEach } from "vitest";
import { render, cleanup } from "@testing-library/react";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";
import { AdminOnlyRoute } from "../../src/components/common/AdminOnlyRoute";
import { useAuthStore } from "../../src/stores/authStore";
import type { Role } from "../../src/lib/auth";

function setRole(role: Role | null): void {
  if (role === null) {
    useAuthStore.setState({ token: null, identity: null });
    return;
  }
  useAuthStore.setState({
    token: "fake.token.sig",
    identity: {
      user_id: "u-1",
      tenant_id: "t-1",
      username: "alice",
      role,
      exp: Math.floor(Date.now() / 1000) + 3600,
    },
  });
}

function LocationProbe() {
  const loc = useLocation();
  return <div data-testid="location">{loc.pathname}</div>;
}

function renderAt(initialPath: string) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <Routes>
        <Route path="/dashboard" element={<LocationProbe />} />
        <Route element={<AdminOnlyRoute />}>
          <Route
            path="/admin/users"
            element={<div data-testid="admin-page">ADMIN PAGE</div>}
          />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  cleanup();
  setRole(null);
});

describe("AdminOnlyRoute", () => {
  it("renders the child when the caller has ADMIN role", () => {
    setRole("ADMIN");
    const { getByTestId, queryByTestId } = renderAt("/admin/users");
    expect(getByTestId("admin-page").textContent).toBe("ADMIN PAGE");
    expect(queryByTestId("location")).toBeNull();
  });

  it("redirects ANALYST to /dashboard (not /login)", () => {
    setRole("ANALYST");
    const { getByTestId, queryByTestId } = renderAt("/admin/users");
    expect(queryByTestId("admin-page")).toBeNull();
    expect(getByTestId("location").textContent).toBe("/dashboard");
  });

  it("redirects AUDITOR to /dashboard", () => {
    setRole("AUDITOR");
    const { getByTestId, queryByTestId } = renderAt("/admin/users");
    expect(queryByTestId("admin-page")).toBeNull();
    expect(getByTestId("location").textContent).toBe("/dashboard");
  });

  it("redirects unauthenticated callers (no identity) to /dashboard", () => {
    // ProtectedRoute would normally catch this upstream; AdminOnlyRoute
    // still must default to deny.
    setRole(null);
    const { getByTestId, queryByTestId } = renderAt("/admin/users");
    expect(queryByTestId("admin-page")).toBeNull();
    expect(getByTestId("location").textContent).toBe("/dashboard");
  });
});
