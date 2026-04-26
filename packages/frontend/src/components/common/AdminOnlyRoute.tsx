/**
 * AdminOnlyRoute — admin-role-gated extension of <ProtectedRoute>.
 *
 * Used as a wrapper element under <ProtectedRoute> in `App.tsx`:
 *
 *     <Route element={<ProtectedRoute />}>
 *       <Route element={<AdminOnlyRoute />}>
 *         <Route path="/admin/users" element={<AdminUsersPage />} />
 *       </Route>
 *     </Route>
 *
 * The guard assumes auth is already resolved upstream. Non-admins are
 * sent to `/dashboard` (NOT to `/login`) — they're already
 * authenticated, just lacking the role; bouncing them to a login
 * form they already satisfied would be confusing.
 */
import { Navigate, Outlet } from "react-router-dom";
import { useAuthStore } from "../../stores/authStore";

export function AdminOnlyRoute() {
  const isAdmin = useAuthStore((s) => s.hasRole("ADMIN"));
  if (!isAdmin) {
    return <Navigate to="/dashboard" replace />;
  }
  return <Outlet />;
}
