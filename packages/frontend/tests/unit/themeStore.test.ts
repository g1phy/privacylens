/**
 * Tests for stores/themeStore.ts — the thin Zustand wrapper around the
 * pure theme helpers. We verify both (a) the store state updates on
 * transitions and (b) the side effects (DOM + localStorage) happen.
 * Those side effects are owned by `applyTheme`, so this doubles as an
 * integration check between the store and lib/theme.
 */
import { describe, it, expect, beforeEach } from "vitest";
import { useThemeStore } from "../../src/stores/themeStore";
import { THEME_STORAGE_KEY } from "../../src/lib/theme";

beforeEach(() => {
  localStorage.clear();
  document.documentElement.classList.remove("dark");
  delete document.documentElement.dataset.theme;
  // The store was constructed with whatever matchMedia / localStorage
  // looked like at module import; reset to a known "light" state so
  // tests are independent of their order.
  useThemeStore.setState({ theme: "light" });
});

// ── setTheme ────────────────────────────────────────────────────────────────

describe("setTheme", () => {
  it("stores the new theme in state", () => {
    useThemeStore.getState().setTheme("dark");
    expect(useThemeStore.getState().theme).toBe("dark");
  });

  it("writes the .dark class to <html>", () => {
    useThemeStore.getState().setTheme("dark");
    expect(document.documentElement.classList.contains("dark")).toBe(true);
  });

  it("persists to localStorage", () => {
    useThemeStore.getState().setTheme("dark");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
  });

  it("clears the dark class when setting back to light", () => {
    useThemeStore.getState().setTheme("dark");
    useThemeStore.getState().setTheme("light");
    expect(document.documentElement.classList.contains("dark")).toBe(false);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
  });
});

// ── toggleTheme ─────────────────────────────────────────────────────────────

describe("toggleTheme", () => {
  it("light → dark", () => {
    useThemeStore.setState({ theme: "light" });
    useThemeStore.getState().toggleTheme();
    expect(useThemeStore.getState().theme).toBe("dark");
    expect(document.documentElement.classList.contains("dark")).toBe(true);
  });

  it("dark → light", () => {
    useThemeStore.setState({ theme: "dark" });
    document.documentElement.classList.add("dark");
    useThemeStore.getState().toggleTheme();
    expect(useThemeStore.getState().theme).toBe("light");
    expect(document.documentElement.classList.contains("dark")).toBe(false);
  });

  it("round-trips cleanly over many toggles", () => {
    const start = useThemeStore.getState().theme;
    for (let i = 0; i < 6; i++) useThemeStore.getState().toggleTheme();
    // 6 toggles = back to start
    expect(useThemeStore.getState().theme).toBe(start);
  });
});
