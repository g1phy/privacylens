/** @type {import('tailwindcss').Config} */
//
// Theme strategy
// ──────────────
// `darkMode: "class"` — dark theme is opt-in via `<html class="dark">`.
// The toggle writes that class (see src/lib/theme.ts); this means we can
// flip themes synchronously with no React re-render required and test
// pure theme helpers in jsdom without pulling in Tailwind itself.
//
// Colors are exposed as semantic tokens backed by CSS custom properties
// declared in src/index.css. That keeps component call-sites readable —
// `bg-surface` instead of `bg-white dark:bg-slate-900` — and lets us tune
// the palette in one place for the thesis demo.
export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        // Layered surfaces — page → card → elevated popover
        bg: "rgb(var(--pl-bg) / <alpha-value>)",
        surface: "rgb(var(--pl-surface) / <alpha-value>)",
        "surface-elevated": "rgb(var(--pl-surface-elevated) / <alpha-value>)",
        "surface-muted": "rgb(var(--pl-surface-muted) / <alpha-value>)",

        // Text
        "text-primary": "rgb(var(--pl-text-primary) / <alpha-value>)",
        "text-secondary": "rgb(var(--pl-text-secondary) / <alpha-value>)",
        "text-muted": "rgb(var(--pl-text-muted) / <alpha-value>)",

        // Borders
        "border-subtle": "rgb(var(--pl-border-subtle) / <alpha-value>)",
        "border-strong": "rgb(var(--pl-border-strong) / <alpha-value>)",

        // Semantic accents — stable across themes, but CSS vars let us
        // bump saturation on dark backgrounds so they still read well.
        accent: "rgb(var(--pl-accent) / <alpha-value>)",
        "accent-hover": "rgb(var(--pl-accent-hover) / <alpha-value>)",
        "accent-soft": "rgb(var(--pl-accent-soft) / <alpha-value>)",
        danger: "rgb(var(--pl-danger) / <alpha-value>)",
        "danger-soft": "rgb(var(--pl-danger-soft) / <alpha-value>)",
        warning: "rgb(var(--pl-warning) / <alpha-value>)",
        "warning-soft": "rgb(var(--pl-warning-soft) / <alpha-value>)",
        success: "rgb(var(--pl-success) / <alpha-value>)",
        "success-soft": "rgb(var(--pl-success-soft) / <alpha-value>)",

        // Chart-specific — exposed so SVG components don't have to read
        // CSS vars directly at render time.
        "chart-grid": "rgb(var(--pl-chart-grid) / <alpha-value>)",
        "chart-axis": "rgb(var(--pl-chart-axis) / <alpha-value>)",
      },
    },
  },
  plugins: [],
};
