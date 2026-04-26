/**
 * UserMenu — top-right chrome element showing the logged-in identity
 * and a sign-out button.
 *
 * Intentionally compact: a single inline strip with `username · ROLE`
 * and a "Sign out" button. No dropdown, no avatar — Phase A doesn't
 * have profile settings or org switching, so the surface stays small
 * until those features land.
 *
 * When unauthenticated (e.g. on `/login` itself), the component
 * renders nothing rather than a "Sign in" link. The login page is the
 * landing surface for anonymous visitors; we don't need a duplicate
 * call-to-action in the chrome.
 */
import { useNavigate } from "react-router-dom";
import { useAuthStore } from "../../stores/authStore";

export function UserMenu() {
  const navigate = useNavigate();
  const identity = useAuthStore((s) => s.identity);
  const isAuthed = useAuthStore((s) => s.isAuthenticated());
  const logout = useAuthStore((s) => s.logout);

  if (!isAuthed || !identity) {
    return null;
  }

  function onSignOut() {
    logout();
    navigate("/login", { replace: true });
  }

  return (
    <div
      className="flex items-center gap-2 text-xs text-gray-600"
      data-testid="user-menu"
    >
      <span className="font-mono" data-testid="user-menu-identity">
        {identity.username}
        <span className="text-gray-400"> · </span>
        <span className="text-gray-500">{identity.role}</span>
      </span>
      <button
        type="button"
        onClick={onSignOut}
        data-testid="user-menu-signout"
        className="rounded border border-gray-300 px-2 py-0.5 text-[11px] text-gray-700 hover:bg-gray-100 hover:text-gray-900 transition-colors"
        aria-label="Sign out"
        title="Sign out"
      >
        Sign out
      </button>
    </div>
  );
}
