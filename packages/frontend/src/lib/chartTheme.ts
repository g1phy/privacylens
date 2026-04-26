/**
 * chartTheme — the palette for SVG chart primitives.
 *
 * Why a module and not CSS variables?
 *   SVG attributes like `stroke` and `fill` can't reference `var(--…)`
 *   cross-browser reliably (Firefox/Safari are fine; older engines
 *   trip). Exposing a plain JS palette and swapping it on theme
 *   change is both simpler and easier to test.
 *
 * Color choices
 *   • Grid + axis colors follow the theme's chart-grid / chart-axis
 *     CSS vars in spirit — same neutrals, committed as literals so
 *     visx doesn't need to read the DOM.
 *   • Estimate blue stays blue across themes; we only bump brightness
 *     on dark so the bar pops against the darker surface.
 *   • CI68 orange / CI95 red / noise-dominated red-pink follow the
 *     DP-UX conventions established elsewhere in the codebase. These
 *     ARE color-coded, but color is not the only signal — bar width,
 *     error-bar length, and the ⊘ glyph for suppressed groups carry
 *     the same information redundantly.
 *   • `severityColor` in lib/attackSurface.ts uses a parallel palette
 *     for the attack-surface map; it's kept separate because it also
 *     encodes null as a distinct color, which charts don't need.
 */
import { useThemeStore } from "../stores/themeStore";

export interface ChartPalette {
  /** Axis and tick line stroke color. */
  axis: string;
  /** Tick label text fill. */
  axisText: string;
  /** Caption / column-name faint text. */
  mutedText: string;
  /** Zero baseline and gridline color. */
  grid: string;
  /** Default (well-resolved) bar fill. */
  barPrimary: string;
  /** Bar fill when noise dominates the estimate. */
  barDominated: string;
  /** Histogram bar fill (distinct from bar-chart primary). */
  histogram: string;
  /** CI68 error-bar stroke. */
  ci68: string;
  /** CI95 error-bar stroke. */
  ci95: string;
  /** Fill for the hatched suppressed pattern. */
  suppressedFill: string;
  /** Stroke for the hatched suppressed pattern. */
  suppressedStroke: string;
  /** Outline stroke for suppressed bars. */
  suppressedBorder: string;
  /** Background for tooltips. */
  tooltipBg: string;
  /** Border color for tooltips. */
  tooltipBorder: string;
  /** Primary text in tooltips. */
  tooltipText: string;
  /** Secondary/meta text in tooltips. */
  tooltipMuted: string;
}

const LIGHT: ChartPalette = {
  axis: "#e5e7eb",          // gray-200
  axisText: "#6b7280",      // gray-500
  mutedText: "#9ca3af",     // gray-400
  grid: "#e5e7eb",          // gray-200
  barPrimary: "#3b82f6",    // blue-500
  barDominated: "#fca5a5",  // red-300
  histogram: "#6366f1",     // indigo-500
  ci68: "#f97316",          // orange-500
  ci95: "#ef4444",          // red-500
  suppressedFill: "#f3f4f6",    // gray-100
  suppressedStroke: "#6b7280",  // gray-500
  suppressedBorder: "#9ca3af",  // gray-400
  tooltipBg: "#ffffff",
  tooltipBorder: "#e5e7eb",
  tooltipText: "#1f2937",       // gray-800
  tooltipMuted: "#6b7280",      // gray-500
};

const DARK: ChartPalette = {
  axis: "#334155",          // slate-700
  axisText: "#94a3b8",      // slate-400
  mutedText: "#64748b",     // slate-500
  grid: "#334155",          // slate-700
  barPrimary: "#60a5fa",    // blue-400 — brighter against dark
  barDominated: "#f87171",  // red-400
  histogram: "#818cf8",     // indigo-400
  ci68: "#fb923c",          // orange-400
  ci95: "#f87171",          // red-400
  suppressedFill: "#1e293b",    // slate-800
  suppressedStroke: "#94a3b8",  // slate-400 — needs to stay visible
  suppressedBorder: "#475569",  // slate-600
  tooltipBg: "#1e293b",         // slate-800
  tooltipBorder: "#334155",     // slate-700
  tooltipText: "#f1f5f9",       // slate-100
  tooltipMuted: "#94a3b8",      // slate-400
};

/**
 * Get the palette for a given theme. Pure — useful for tests and for
 * places that already know the theme (e.g. read directly from props).
 */
export function paletteFor(theme: "light" | "dark"): ChartPalette {
  return theme === "dark" ? DARK : LIGHT;
}

/**
 * React hook — chart components call this and re-render whenever the
 * user flips the theme. Subscribing via Zustand avoids prop-drilling a
 * palette through every chart call-site.
 */
export function useChartPalette(): ChartPalette {
  const theme = useThemeStore((s) => s.theme);
  return paletteFor(theme);
}
