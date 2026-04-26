/**
 * themeStore — thin Zustand wrapper around the pure helpers in
 * `lib/theme.ts`. Exists so React components can re-render in response
 * to theme changes (e.g. the ThemeToggle swapping its icon).
 *
 * Initialization
 * ──────────────
 * `main.tsx` has already called `applyTheme(resolveInitialTheme())`
 * before this store first runs, so we just mirror that state here.
 * Doing the apply-before-mount dance avoids the flash of the wrong
 * theme on first paint.
 */
import { create } from "zustand";
import { applyTheme, oppositeTheme, resolveInitialTheme, type Theme } from "../lib/theme";

interface ThemeStore {
  theme: Theme;
  setTheme: (t: Theme) => void;
  toggleTheme: () => void;
}

export const useThemeStore = create<ThemeStore>((set, get) => ({
  theme: resolveInitialTheme(),

  setTheme: (t) => {
    applyTheme(t);
    set({ theme: t });
  },

  toggleTheme: () => {
    const next = oppositeTheme(get().theme);
    applyTheme(next);
    set({ theme: next });
  },
}));
