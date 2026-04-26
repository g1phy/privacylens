/**
 * Theme helpers — pure, framework-agnostic, safe to call before React
 * mounts.
 *
 * These are deliberately not hooks. They read from / write to the DOM
 * directly (`<html class="dark">`) and to `localStorage`. That lets
 * `main.tsx` resolve and apply the theme *before* `ReactDOM.createRoot`
 * runs, which prevents a light-to-dark flash on load for dark-mode users.
 *
 * The Zustand store in `stores/themeStore.ts` wraps these for React
 * components that need to re-render on change (mainly the toggle).
 */

export type Theme = "light" | "dark";

/** Key used for persisting the user's choice across sessions. */
export const THEME_STORAGE_KEY = "pl-theme";

/** The class name we add to <html> to opt into dark mode. Matches
 *  `darkMode: "class"` in tailwind.config.js. */
export const DARK_CLASS = "dark";

function isTheme(v: unknown): v is Theme {
  return v === "light" || v === "dark";
}

/**
 * Read the user's previously-saved theme from localStorage, if any.
 * Returns `null` when no valid value is stored or when storage isn't
 * available (SSR, jsdom without localStorage, privacy-mode browsers).
 */
export function readStoredTheme(): Theme | null {
  try {
    const v = globalThis.localStorage?.getItem(THEME_STORAGE_KEY);
    return isTheme(v) ? v : null;
  } catch {
    // localStorage can throw in Safari private mode.
    return null;
  }
}

/**
 * Read the OS-level preference via `prefers-color-scheme`. Falls back
 * to `"light"` when `matchMedia` is unavailable (older browsers, jsdom
 * without a shim).
 */
export function readSystemTheme(): Theme {
  try {
    if (typeof globalThis.matchMedia === "function") {
      return globalThis.matchMedia("(prefers-color-scheme: dark)").matches
        ? "dark"
        : "light";
    }
  } catch {
    /* fall through */
  }
  return "light";
}

/**
 * The theme we should render on first paint:
 *   1. user's explicit saved choice, if any
 *   2. OS preference
 *   3. light
 *
 * Pure — safe to call at module load, inside tests, anywhere.
 */
export function resolveInitialTheme(): Theme {
  return readStoredTheme() ?? readSystemTheme();
}

/**
 * Commit a theme: toggle the `.dark` class on `<html>` *and* persist
 * the choice. Called eagerly from main.tsx before React mounts, and
 * again on every toggle from the store.
 *
 * Writing the class before React renders is what prevents the flash;
 * the store doesn't own this operation, only mirrors it for hooks.
 */
export function applyTheme(theme: Theme): void {
  try {
    const root = globalThis.document?.documentElement;
    if (root) {
      root.classList.toggle(DARK_CLASS, theme === "dark");
      // Keep the data attribute in sync so non-Tailwind CSS (e.g.
      // the <input> dark styling in index.css) and screen readers can
      // observe the current mode.
      root.dataset.theme = theme;
    }
  } catch {
    /* no DOM — nothing to do */
  }
  try {
    globalThis.localStorage?.setItem(THEME_STORAGE_KEY, theme);
  } catch {
    /* storage unavailable — remember in-memory only */
  }
}

/** Flip the argument. Small, but worth a name so call-sites read well. */
export function oppositeTheme(t: Theme): Theme {
  return t === "dark" ? "light" : "dark";
}
