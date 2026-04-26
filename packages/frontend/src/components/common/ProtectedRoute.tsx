/**
 * ProtectedRoute — route guard that redirects unauthenticated visitors
 * to `/login`.
 *
 * Used as a wrapper element in `App.tsx`:
 *
 *     <Route element={<ProtectedRoute />}>
 *       <Route path="/dashboard" element={<DashboardPage />} />
 *       …
 *     </Route>
 *
 * It runs synchronously on mount — no suspense, no loading flash —
 * because the auth store rehydrates from `localStorage` in its
 * initializer, before the first render.
 *
 * The `?next=…` query param preserves the originally-requested path
 * so a successful login lands the user where they were going, not on
 * the dashboard.
 */
import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useAuthStore } from "../../stores/authStore";

export function ProtectedRoute() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated());
  const location = useLocation();

  if (!isAuthenticated) {
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/login?next=${next}`} replace />;
  }
  return <Outlet />;
}
