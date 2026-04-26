/**
 * ThemeToggle — the single control the user has over light/dark mode.
 *
 * Design goals
 * ────────────
 * • Keyboard-accessible: native <button>, so Tab / Space / Enter work
 *   with no extra wiring. `aria-pressed` tells AT users the current
 *   state; `aria-label` names the action, not the state.
 * • Zero layout impact: fixed 28×28 hit-target matching the nav pill
 *   heights so it sits flush with NavLink pills on every page.
 * • Inline SVG icons instead of an icon font — avoids a dependency and
 *   keeps the toggle renderable in the jsdom test env.
 *
 * The toggle only flips state; it does *not* own initialisation. That
 * happens once in main.tsx (before the React tree mounts) to avoid a
 * light-to-dark flash.
 */
import { useThemeStore } from "../../stores/themeStore";

function SunIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      className="w-4 h-4"
      aria-hidden="true"
    >
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" />
    </svg>
  );
}

function MoonIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      className="w-4 h-4"
      aria-hidden="true"
    >
      <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z" />
    </svg>
  );
}

export function ThemeToggle() {
  const theme = useThemeStore((s) => s.theme);
  const toggle = useThemeStore((s) => s.toggleTheme);
  const isDark = theme === "dark";

  return (
    <button
      type="button"
      onClick={toggle}
      aria-pressed={isDark}
      aria-label={isDark ? "Switch to light theme" : "Switch to dark theme"}
      title={isDark ? "Light mode" : "Dark mode"}
      data-testid="theme-toggle"
      className="
        inline-flex items-center justify-center
        w-7 h-7 rounded
        text-gray-600 hover:text-gray-900 hover:bg-gray-100
        border border-transparent
        focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1
        focus-visible:ring-blue-500
        transition-colors
      "
    >
      {isDark ? <SunIcon /> : <MoonIcon />}
    </button>
  );
}
