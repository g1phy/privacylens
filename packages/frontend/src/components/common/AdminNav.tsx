/**
 * AdminNav — small "Admin" link group surfaced in the top nav for
 * users with the ADMIN role. Hidden completely for everyone else so
 * the surface area stays minimal for analysts/auditors.
 *
 * Two links: Users + Dataset wizard. Adding more admin pages? Add
 * them here so they're discoverable from the top nav.
 */
import { Link, useLocation } from "react-router-dom";
import { useAuthStore } from "../../stores/authStore";

function AdminNavLink({ to, label }: { to: string; label: string }) {
  const { pathname } = useLocation();
  const active = pathname.startsWith(to);
  return (
    <Link
      to={to}
      className={`px-3 py-1.5 text-sm rounded transition-colors ${
        active
          ? "bg-indigo-100 text-indigo-700 font-medium"
          : "text-gray-600 hover:text-gray-900 hover:bg-gray-100"
      }`}
      data-testid={`admin-nav-${to.replace(/\//g, "-")}`}
    >
      {label}
    </Link>
  );
}

export function AdminNav() {
  const isAdmin = useAuthStore((s) => s.hasRole("ADMIN"));
  if (!isAdmin) return null;

  return (
    <nav
      className="flex gap-1 border-l border-gray-200 pl-3 ml-1"
      data-testid="admin-nav"
      aria-label="Admin navigation"
    >
      <AdminNavLink to="/admin/users" label="Users" />
      <AdminNavLink to="/admin/datasets/new" label="New dataset" />
    </nav>
  );
}
