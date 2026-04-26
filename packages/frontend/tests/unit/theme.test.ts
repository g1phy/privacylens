/**
 * Tests for lib/theme.ts — pure helpers that own resolution, persistence
 * and DOM application of the light/dark theme. Runs in jsdom so
 * `localStorage`, `document.documentElement` and `matchMedia` (shimmed
 * below) are all available.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import {
  THEME_STORAGE_KEY,
  applyTheme,
  oppositeTheme,
  readStoredTheme,
  readSystemTheme,
  resolveInitialTheme,
} from "../../src/lib/theme";

// ── matchMedia shim ──────────────────────────────────────────────────────────
// jsdom doesn't provide matchMedia. Tests that care about system pref install
// a stub via this helper; tests that don't care leave it absent so we also
// exercise the "no matchMedia" fallback path.

function installMatchMedia(prefersDark: boolean) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn().mockImplementation((query: string) => ({
      matches: query.includes("dark") ? prefersDark : false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  );
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.classList.remove("dark");
  delete document.documentElement.dataset.theme;
  vi.unstubAllGlobals();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

// ── readStoredTheme ─────────────────────────────────────────────────────────

describe("readStoredTheme", () => {
  it("returns null when nothing is stored", () => {
    expect(readStoredTheme()).toBeNull();
  });

  it("returns 'dark' when 'dark' was persisted", () => {
    localStorage.setItem(THEME_STORAGE_KEY, "dark");
    expect(readStoredTheme()).toBe("dark");
  });

  it("returns 'light' when 'light' was persisted", () => {
    localStorage.setItem(THEME_STORAGE_KEY, "light");
    expect(readStoredTheme()).toBe("light");
  });

  it("returns null for a corrupted / unexpected value", () => {
    localStorage.setItem(THEME_STORAGE_KEY, "neon");
    expect(readStoredTheme()).toBeNull();
  });
});

// ── readSystemTheme ─────────────────────────────────────────────────────────

describe("readSystemTheme", () => {
  it("returns 'light' when matchMedia is unavailable (no shim)", () => {
    // jsdom's default: matchMedia is undefined → helper falls through.
    expect(readSystemTheme()).toBe("light");
  });

  it("returns 'dark' when the OS prefers dark", () => {
    installMatchMedia(true);
    expect(readSystemTheme()).toBe("dark");
  });

  it("returns 'light' when the OS prefers light", () => {
    installMatchMedia(false);
    expect(readSystemTheme()).toBe("light");
  });
});

// ── resolveInitialTheme ─────────────────────────────────────────────────────

describe("resolveInitialTheme", () => {
  it("user's saved choice wins over system preference", () => {
    installMatchMedia(true); // OS says dark
    localStorage.setItem(THEME_STORAGE_KEY, "light");
    expect(resolveInitialTheme()).toBe("light");
  });

  it("falls back to system preference when nothing is saved", () => {
    installMatchMedia(true);
    expect(resolveInitialTheme()).toBe("dark");
  });

  it("defaults to 'light' with no saved choice and no matchMedia support", () => {
    expect(resolveInitialTheme()).toBe("light");
  });
});

// ── applyTheme ──────────────────────────────────────────────────────────────

describe("applyTheme", () => {
  it("adds the 'dark' class to <html> when applying dark", () => {
    applyTheme("dark");
    expect(document.documentElement.classList.contains("dark")).toBe(true);
  });

  it("removes the 'dark' class when applying light", () => {
    document.documentElement.classList.add("dark");
    applyTheme("light");
    expect(document.documentElement.classList.contains("dark")).toBe(false);
  });

  it("mirrors the theme onto data-theme for non-Tailwind styling", () => {
    applyTheme("dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
    applyTheme("light");
    expect(document.documentElement.dataset.theme).toBe("light");
  });

  it("persists the theme to localStorage", () => {
    applyTheme("dark");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    applyTheme("light");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
  });

  it("is idempotent — applying dark twice leaves a single class", () => {
    applyTheme("dark");
    applyTheme("dark");
    const classes = Array.from(document.documentElement.classList).filter(
      (c) => c === "dark",
    );
    expect(classes).toHaveLength(1);
  });
});

// ── oppositeTheme ───────────────────────────────────────────────────────────

describe("oppositeTheme", () => {
  it("inverts", () => {
    expect(oppositeTheme("light")).toBe("dark");
    expect(oppositeTheme("dark")).toBe("light");
  });
});
