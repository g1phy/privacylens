/**
 * Tests for lib/chartTheme.ts — the palette that visx components use.
 *
 * These look trivial because the module intentionally *is* trivial:
 * two frozen objects and a switch. The point is to guard against
 * someone accidentally removing a key that a chart depends on, or
 * setting the same color for two semantically distinct signals (e.g.
 * CI68 and CI95 collapsing to the same color would erase an axis of
 * information for color-sighted users).
 */
import { describe, it, expect } from "vitest";
import { paletteFor, type ChartPalette } from "../../src/lib/chartTheme";

const REQUIRED_KEYS: (keyof ChartPalette)[] = [
  "axis",
  "axisText",
  "mutedText",
  "grid",
  "barPrimary",
  "barDominated",
  "histogram",
  "ci68",
  "ci95",
  "suppressedFill",
  "suppressedStroke",
  "suppressedBorder",
  "tooltipBg",
  "tooltipBorder",
  "tooltipText",
  "tooltipMuted",
];

describe("paletteFor", () => {
  it("exposes the full key set for light", () => {
    const p = paletteFor("light");
    for (const k of REQUIRED_KEYS) {
      expect(p[k], `light palette missing ${k}`).toBeTruthy();
    }
  });

  it("exposes the full key set for dark", () => {
    const p = paletteFor("dark");
    for (const k of REQUIRED_KEYS) {
      expect(p[k], `dark palette missing ${k}`).toBeTruthy();
    }
  });

  it("light and dark differ — we're not shipping the same colors twice", () => {
    const l = paletteFor("light");
    const d = paletteFor("dark");
    // At minimum the surface and text colors have to change.
    expect(l.tooltipBg).not.toBe(d.tooltipBg);
    expect(l.axisText).not.toBe(d.axisText);
    expect(l.grid).not.toBe(d.grid);
  });

  it("CI68 and CI95 are distinct in both themes (color is a signal)", () => {
    expect(paletteFor("light").ci68).not.toBe(paletteFor("light").ci95);
    expect(paletteFor("dark").ci68).not.toBe(paletteFor("dark").ci95);
  });

  it("barPrimary and barDominated are distinct — noise-dominated bars must stand out", () => {
    expect(paletteFor("light").barPrimary).not.toBe(paletteFor("light").barDominated);
    expect(paletteFor("dark").barPrimary).not.toBe(paletteFor("dark").barDominated);
  });

  it("histogram fill is distinct from bar-chart primary — different chart types read differently", () => {
    expect(paletteFor("light").histogram).not.toBe(paletteFor("light").barPrimary);
    expect(paletteFor("dark").histogram).not.toBe(paletteFor("dark").barPrimary);
  });
});
