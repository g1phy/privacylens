/**
 * TrustRadar — §13.3 Trust Radar.
 *
 * A small 5-axis SVG radar glyph (default 48×48 px) summarising the
 * trust profile of a result envelope. Intended to be dense enough to
 * drop into a history row without dominating it.
 *
 * Three affordances for accessibility and colour-blindness:
 *   - Fill colour encodes the severity bucket (red/amber/green).
 *   - Polygon *shape* encodes the per-axis scores — a balanced
 *     pentagon is a trustworthy result, a spike to the origin is a
 *     weak axis. Shape is independent of colour, so the signal
 *     survives grayscale and colour-blindness.
 *   - Accessible name (aria-label) names the weakest axis explicitly
 *     so screen readers get the same headline a sighted user would
 *     pick up from the polygon.
 */
import { useMemo } from "react";
import type { QueryResultEnvelope } from "shared/types";
import {
  AXIS_LABELS,
  AXIS_ORDER,
  computeTrustAxes,
  radarSeverity,
  weakestAxis,
  type TrustAxes,
} from "../../lib/trustRadar";

interface TrustRadarProps {
  envelope: QueryResultEnvelope | null;
  session?: QueryResultEnvelope[];
  size?: number;
  /** Optional onClick — lets the caller open a detail panel. */
  onClick?: () => void;
  /** Renders a numeric legend beside the glyph. */
  withLabel?: boolean;
}

const COLORS: Record<"green" | "amber" | "red", { fill: string; stroke: string }> = {
  green: { fill: "rgba(34, 197, 94, 0.28)", stroke: "rgb(22, 163, 74)" },
  amber: { fill: "rgba(245, 158, 11, 0.28)", stroke: "rgb(217, 119, 6)" },
  red: { fill: "rgba(239, 68, 68, 0.28)", stroke: "rgb(220, 38, 38)" },
};

function polygonPoints(axes: TrustAxes, cx: number, cy: number, r: number): string {
  const n = AXIS_ORDER.length;
  return AXIS_ORDER.map((k, i) => {
    const angle = -Math.PI / 2 + (i * 2 * Math.PI) / n;
    const value = Number.isFinite(axes[k]) ? axes[k] : 0;
    const radius = r * Math.max(0, Math.min(1, value));
    return [cx + radius * Math.cos(angle), cy + radius * Math.sin(angle)].join(",");
  }).join(" ");
}

function gridPoints(level: number, cx: number, cy: number, r: number): string {
  const n = AXIS_ORDER.length;
  return Array.from({ length: n })
    .map((_, i) => {
      const angle = -Math.PI / 2 + (i * 2 * Math.PI) / n;
      const radius = r * level;
      return [cx + radius * Math.cos(angle), cy + radius * Math.sin(angle)].join(",");
    })
    .join(" ");
}

export function TrustRadar({
  envelope,
  session = [],
  size = 48,
  onClick,
  withLabel = false,
}: TrustRadarProps) {
  const axes = useMemo<TrustAxes | null>(() => {
    if (!envelope) return null;
    return computeTrustAxes(envelope, session);
  }, [envelope, session]);

  if (!axes) {
    return (
      <span
        className="inline-block rounded border border-gray-200 bg-gray-50 text-[10px] text-gray-400 px-1"
        style={{ width: size, height: size, lineHeight: `${size}px`, textAlign: "center" }}
        data-testid="trust-radar-empty"
        aria-label="No trust data"
      >
        —
      </span>
    );
  }

  const severity = radarSeverity(axes);
  const weak = weakestAxis(axes);
  const colors = COLORS[severity];
  const cx = size / 2;
  const cy = size / 2;
  const r = size / 2 - 2;
  const poly = polygonPoints(axes, cx, cy, r);

  const ariaLabel =
    severity === "green"
      ? `Trust radar: all axes healthy (weakest: ${AXIS_LABELS[weak]} ${axes[weak].toFixed(2)})`
      : severity === "amber"
      ? `Trust radar: caution — weakest axis ${AXIS_LABELS[weak]} at ${axes[weak].toFixed(2)}`
      : `Trust radar: weak — re-run recommended. ${AXIS_LABELS[weak]} at ${axes[weak].toFixed(2)}`;

  const tooltipLines = [
    `${AXIS_LABELS[weak]}: ${axes[weak].toFixed(2)} (weakest)`,
    ...AXIS_ORDER.filter((k) => k !== weak).map(
      (k) =>
        `${AXIS_LABELS[k]}: ${axes[k].toFixed(2)}${
          axes.unavailable.has(k) ? " (unavailable)" : ""
        }`
    ),
  ];

  const Wrapper: "button" | "div" = onClick ? "button" : "div";
  const wrapperProps = onClick
    ? {
        type: "button" as const,
        onClick,
        className:
          "inline-flex items-center gap-1 focus:outline-none focus:ring-2 focus:ring-indigo-400 rounded",
      }
    : { className: "inline-flex items-center gap-1" };

  return (
    <Wrapper {...wrapperProps} data-testid="trust-radar" title={tooltipLines.join("\n")}>
      <svg
        width={size}
        height={size}
        role="img"
        aria-label={ariaLabel}
        data-testid="trust-radar-svg"
        data-severity={severity}
      >
        {/* Grid */}
        {[0.25, 0.5, 0.75, 1].map((level) => (
          <polygon
            key={level}
            points={gridPoints(level, cx, cy, r)}
            fill="none"
            stroke="currentColor"
            strokeOpacity={0.15}
            strokeWidth={0.5}
            className="text-gray-500"
          />
        ))}

        {/* Axis spokes */}
        {AXIS_ORDER.map((_, i) => {
          const angle = -Math.PI / 2 + (i * 2 * Math.PI) / AXIS_ORDER.length;
          const x = cx + r * Math.cos(angle);
          const y = cy + r * Math.sin(angle);
          return (
            <line
              key={i}
              x1={cx}
              y1={cy}
              x2={x}
              y2={y}
              stroke="currentColor"
              strokeOpacity={0.1}
              strokeWidth={0.5}
              className="text-gray-500"
            />
          );
        })}

        {/* Polygon */}
        <polygon
          points={poly}
          fill={colors.fill}
          stroke={colors.stroke}
          strokeWidth={1.25}
        />
      </svg>
      {withLabel && (
        <span className="text-[11px] font-medium text-gray-600">
          {severity}
        </span>
      )}
    </Wrapper>
  );
}
