/**
 * NoiseSandboxPanel — §13.2 Noise Sandbox.
 *
 * A self-contained panel that renders, for each (non-suppressed) bar,
 * a vertical dot plot of ~80 posterior draws from Laplace(0, σ) or
 * Gaussian(0, σ) centred on the published estimate. The X axis
 * mirrors the chart's bar layout so the visual metaphor is obvious:
 * "for each bar you can see above, here are 80 equally-valid
 * alternative answers the noise could have drawn."
 *
 * All sampling is client-side — see lib/noiseSampling.ts. No
 * additional request is made, no budget is spent.
 *
 * Controls:
 *   - Toggle checkbox: show / hide the panel.
 *   - Reroll button (keyboard `R` when panel is focused): advances
 *     the deterministic seed to draw a fresh cloud.
 *   - ε × slider: rescales σ client-side to preview the privacy /
 *     utility trade-off at 0.1×, 0.5×, 1×, 2×, 5× of the spent ε.
 *     Explicitly labelled "visual preview — no new budget spent"
 *     so it cannot be mistaken for a new query.
 *
 * Accessibility:
 *   - Native <button> + <input type="checkbox"> + <select>.
 *   - The cloud encodes value via vertical position + density —
 *     not colour alone — so it degrades gracefully for colour-blind
 *     readers and in print.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { scaleBand, scaleLinear } from "@visx/scale";
import { AxisLeft } from "@visx/axis";
import type { ChartDataPoint } from "../../lib/chartData";
import { useChartPalette } from "../../lib/chartTheme";
import {
  isSandboxSupported,
  sampleCloud,
  toSandboxMechanism,
  type SandboxMechanism,
} from "../../lib/noiseSampling";

const MARGIN = { top: 12, right: 24, bottom: 28, left: 64 };
const SAMPLE_COUNT = 80;
const EPSILON_STEPS = [0.1, 0.5, 1, 2, 5] as const;
const DEFAULT_HEIGHT = 180;

interface NoiseSandboxPanelProps {
  points: ChartDataPoint[];
  /** Per-bar noise scales, keyed by point label. */
  noiseScaleByLabel: Record<string, number>;
  mechanism: string | null | undefined;
  uncertaintyType: string | null | undefined;
  width?: number;
  height?: number;
  initiallyOpen?: boolean;
}

function formatValue(v: number): string {
  if (Math.abs(v) >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (Math.abs(v) >= 1_000) return `${(v / 1_000).toFixed(1)}k`;
  return v.toFixed(1);
}

export function NoiseSandboxPanel({
  points,
  noiseScaleByLabel,
  mechanism,
  uncertaintyType,
  width = 600,
  height = DEFAULT_HEIGHT,
  initiallyOpen = false,
}: NoiseSandboxPanelProps) {
  const [open, setOpen] = useState(initiallyOpen);
  const [reroll, setReroll] = useState(0);
  const [epsilonScale, setEpsilonScale] = useState(1);
  const palette = useChartPalette();
  const rootRef = useRef<HTMLDivElement | null>(null);

  const sandboxMech: SandboxMechanism | null = useMemo(
    () => toSandboxMechanism(mechanism ?? null),
    [mechanism]
  );
  const supported =
    sandboxMech !== null && isSandboxSupported(uncertaintyType ?? null);

  const nonSuppressed = useMemo(
    () => points.filter((p) => !p.suppressed),
    [points]
  );

  const innerWidth = width - MARGIN.left - MARGIN.right;
  const innerHeight = height - MARGIN.top - MARGIN.bottom;

  // Build scales. Y is keyed off the CI95 envelope of the original
  // points plus the inflated σ from the largest epsilonScale preview,
  // so a 0.1× preview can still fit its (wider) cloud in frame.
  const { xScale, yScale } = useMemo(() => {
    const labels = nonSuppressed.map((p) => p.label);
    const widenK = 4 / Math.max(epsilonScale, 1e-9); // ~95% coverage budget
    const allLow = nonSuppressed.map(
      (p) => p.estimate - widenK * (noiseScaleByLabel[p.label] ?? 0)
    );
    const allHigh = nonSuppressed.map(
      (p) => p.estimate + widenK * (noiseScaleByLabel[p.label] ?? 0)
    );
    const rawMin = Math.min(0, ...allLow);
    const rawMax = Math.max(0, ...allHigh);
    const pad = (rawMax - rawMin) * 0.08 || 10;

    return {
      xScale: scaleBand({
        domain: labels.length ? labels : ["—"],
        range: [0, innerWidth],
        padding: 0.35,
      }),
      yScale: scaleLinear({
        domain: [rawMin - pad, rawMax + pad],
        range: [innerHeight, 0],
        nice: true,
      }),
    };
  }, [nonSuppressed, noiseScaleByLabel, epsilonScale, innerWidth, innerHeight]);

  // Actually produce the cloud points.
  const cloud = useMemo(() => {
    if (!open || !supported || !sandboxMech) return [];
    return nonSuppressed.flatMap((p) => {
      const sigma = noiseScaleByLabel[p.label] ?? 0;
      if (sigma <= 0) return [];
      const xs = sampleCloud({
        label: p.label,
        estimate: p.estimate,
        noiseScale: sigma,
        mechanism: sandboxMech,
        count: SAMPLE_COUNT,
        reroll,
        epsilonScale,
      });
      return xs.map((value, i) => ({ label: p.label, value, idx: i }));
    });
  }, [
    open,
    supported,
    sandboxMech,
    nonSuppressed,
    noiseScaleByLabel,
    reroll,
    epsilonScale,
  ]);

  const handleReroll = useCallback(() => setReroll((r) => r + 1), []);

  // Keyboard `R` to reroll when panel is focused. Always mirrored by
  // a visible button so keyboard users aren't second-class.
  useEffect(() => {
    if (!open) return;
    const el = rootRef.current;
    if (!el) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() === "r" && !e.metaKey && !e.ctrlKey && !e.altKey) {
        handleReroll();
      }
    };
    el.addEventListener("keydown", onKey);
    return () => {
      el.removeEventListener("keydown", onKey);
    };
  }, [open, handleReroll]);

  return (
    <div
      ref={rootRef}
      tabIndex={-1}
      className="mt-2 rounded border border-gray-200 bg-gray-50/60 text-xs focus:outline-none"
      data-testid="noise-sandbox-panel"
    >
      {/* Control bar */}
      <div className="flex items-center gap-3 flex-wrap px-3 py-2">
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={open}
            onChange={(e) => setOpen(e.target.checked)}
            disabled={!supported}
            data-testid="noise-sandbox-toggle"
            aria-label="Noise Sandbox"
          />
          <span className="font-medium text-gray-700">Noise Sandbox</span>
        </label>
        {!supported && (
          <span
            className="text-[11px] text-gray-500"
            data-testid="noise-sandbox-unsupported"
          >
            not available for this mechanism
          </span>
        )}
        {supported && (
          <>
            <span className="text-gray-400">·</span>
            <button
              type="button"
              onClick={handleReroll}
              disabled={!open}
              data-testid="noise-sandbox-reroll"
              className={`border rounded px-2 py-0.5 transition-colors ${
                open
                  ? "border-gray-300 text-gray-700 hover:border-indigo-400 hover:text-indigo-700"
                  : "border-gray-200 text-gray-300 cursor-not-allowed"
              }`}
              title="Reroll cloud (R)"
            >
              ↻ Reroll
            </button>
            <label className="flex items-center gap-2">
              <span className="text-gray-500">ε ×</span>
              <select
                value={epsilonScale}
                onChange={(e) => setEpsilonScale(Number(e.target.value))}
                disabled={!open}
                data-testid="noise-sandbox-epsilon"
                className="border border-gray-300 rounded px-1 py-0.5"
              >
                {EPSILON_STEPS.map((v) => (
                  <option key={v} value={v}>
                    {v}×
                  </option>
                ))}
              </select>
            </label>
            <span className="ml-auto text-[11px] text-gray-500">
              visual preview — no new budget spent
            </span>
          </>
        )}
      </div>

      {/* Cloud SVG */}
      {open && supported && (
        <svg
          width={width}
          height={height}
          data-testid="noise-sandbox-svg"
          className="block"
        >
          <g transform={`translate(${MARGIN.left},${MARGIN.top})`}>
            {/* Zero/estimate reference lines per bar */}
            {nonSuppressed.map((p) => {
              const band = xScale(p.label);
              if (band == null) return null;
              const bw = xScale.bandwidth();
              const yEst = yScale(p.estimate);
              return (
                <line
                  key={`ref-${p.label}`}
                  x1={band + bw * 0.1}
                  x2={band + bw * 0.9}
                  y1={yEst}
                  y2={yEst}
                  stroke={palette.axis}
                  strokeWidth={1.5}
                  strokeDasharray="3,3"
                  opacity={0.7}
                />
              );
            })}

            {/* Cloud points */}
            {cloud.map((pt) => {
              const band = xScale(pt.label);
              if (band == null) return null;
              const bw = xScale.bandwidth();
              // Horizontal jitter by sample index so overlapping dots
              // spread across the band rather than stack.
              const jitter =
                (((pt.idx * 2654435761) >>> 0) % 1000) / 1000;
              const cx = band + bw * (0.1 + jitter * 0.8);
              const cy = yScale(pt.value);
              return (
                <circle
                  key={`${pt.label}-${pt.idx}`}
                  cx={cx}
                  cy={cy}
                  r={1.6}
                  fill={palette.barPrimary}
                  opacity={0.22}
                />
              );
            })}

            {/* Per-bar label */}
            {nonSuppressed.map((p) => {
              const band = xScale(p.label);
              if (band == null) return null;
              const bw = xScale.bandwidth();
              return (
                <text
                  key={`lbl-${p.label}`}
                  x={band + bw / 2}
                  y={innerHeight + 16}
                  textAnchor="middle"
                  fontSize={10}
                  fill={palette.axisText}
                >
                  {p.label}
                </text>
              );
            })}

            <AxisLeft
              scale={yScale}
              numTicks={4}
              tickFormat={(v) => formatValue(v as number)}
              tickLabelProps={{
                fontSize: 10,
                fill: palette.axisText,
                textAnchor: "end",
                dy: 3,
                dx: -4,
              }}
              stroke={palette.axis}
              tickStroke={palette.axis}
            />
          </g>
        </svg>
      )}
    </div>
  );
}
