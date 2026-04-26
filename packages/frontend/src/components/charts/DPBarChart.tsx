/**
 * DPBarChart — differentially-private bar chart.
 *
 * Each bar shows the noisy point estimate. Error bars show the 68% CI
 * (orange) and 95% CI (red). Suppressed groups render with a ⊘ pattern.
 * A tooltip shows exact values on hover.
 */

import { useMemo, useId } from "react";
import { scaleBand, scaleLinear } from "@visx/scale";
import { AxisBottom, AxisLeft } from "@visx/axis";
import { Bar } from "@visx/shape";
import { Group } from "@visx/group";
import { useTooltip, TooltipWithBounds } from "@visx/tooltip";
import type { ChartDataPoint } from "../../lib/chartData";
import { useChartPalette } from "../../lib/chartTheme";

interface DPBarChartProps {
  points: ChartDataPoint[];
  column: string;
  width?: number;
  height?: number;
}

const MARGIN = { top: 16, right: 24, bottom: 48, left: 64 };

function formatValue(v: number): string {
  if (Math.abs(v) >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (Math.abs(v) >= 1_000) return `${(v / 1_000).toFixed(1)}k`;
  return v.toFixed(1);
}

interface TooltipData {
  label: string;
  estimate: number;
  ci68: [number, number];
  ci95: [number, number];
  snr: number;
  suppressed: boolean;
}

export function DPBarChart({
  points,
  column,
  width = 600,
  height = 320,
}: DPBarChartProps) {
  const patternId = useId().replace(/:/g, "_");
  const palette = useChartPalette();
  const { showTooltip, hideTooltip, tooltipData, tooltipLeft, tooltipTop, tooltipOpen } =
    useTooltip<TooltipData>();

  const innerWidth = width - MARGIN.left - MARGIN.right;
  const innerHeight = height - MARGIN.top - MARGIN.bottom;

  const { xScale, yScale, yMin, yMax } = useMemo(() => {
    const labels = points.map((p) => p.label);

    // Y domain: cover all CI99 bounds
    const allLow = points.map((p) => (p.suppressed ? 0 : p.ci99[0]));
    const allHigh = points.map((p) => (p.suppressed ? 0 : p.ci99[1]));
    const rawMin = Math.min(0, ...allLow);
    const rawMax = Math.max(0, ...allHigh);
    const pad = (rawMax - rawMin) * 0.1 || 10;

    const yMin = rawMin - pad;
    const yMax = rawMax + pad;

    const xScale = scaleBand({
      domain: labels,
      range: [0, innerWidth],
      padding: 0.35,
    });

    const yScale = scaleLinear({
      domain: [yMin, yMax],
      range: [innerHeight, 0],
      nice: true,
    });

    return { xScale, yScale, yMin, yMax };
  }, [points, innerWidth, innerHeight]);

  const zero = yScale(0);

  return (
    <div className="relative select-none">
      <svg width={width} height={height}>
        <defs>
          {/* Hatched pattern for suppressed bars */}
          <pattern
            id={patternId}
            width={8}
            height={8}
            patternUnits="userSpaceOnUse"
            patternTransform="rotate(45)"
          >
            <rect width={8} height={8} fill={palette.suppressedFill} />
            <line x1={0} y1={0} x2={0} y2={8} stroke={palette.suppressedStroke} strokeWidth={3} />
          </pattern>
        </defs>

        <Group left={MARGIN.left} top={MARGIN.top}>
          {/* Zero baseline */}
          {yMin < 0 && yMax > 0 && (
            <line
              x1={0}
              x2={innerWidth}
              y1={zero}
              y2={zero}
              stroke={palette.grid}
              strokeWidth={1}
            />
          )}

          {points.map((p) => {
            const x = xScale(p.label) ?? 0;
            const bw = xScale.bandwidth();
            const cx = x + bw / 2;

            if (p.suppressed) {
              return (
                <g key={p.label}>
                  <Bar
                    x={x}
                    y={yScale(yMax * 0.4)}
                    width={bw}
                    height={innerHeight - yScale(yMax * 0.4)}
                    fill={`url(#${patternId})`}
                    opacity={0.85}
                    rx={3}
                    stroke={palette.suppressedBorder}
                    strokeWidth={1}
                  />
                  <text
                    x={cx}
                    y={innerHeight / 2 + 6}
                    textAnchor="middle"
                    fontSize={18}
                    fill={palette.suppressedStroke}
                    fontWeight="bold"
                  >
                    ⊘
                  </text>
                  <text
                    x={cx}
                    y={innerHeight / 2 + 22}
                    textAnchor="middle"
                    fontSize={9}
                    fill={palette.mutedText}
                  >
                    suppressed
                  </text>
                </g>
              );
            }

            const estimateY = yScale(p.estimate);
            const barY = Math.min(estimateY, zero);
            const barH = Math.abs(estimateY - zero);

            // CI95 error bar bounds
            const ci95Lo = yScale(p.ci95[0]);
            const ci95Hi = yScale(p.ci95[1]);
            // CI68 error bar bounds
            const ci68Lo = yScale(p.ci68[0]);
            const ci68Hi = yScale(p.ci68[1]);

            const capW = bw * 0.3;

            return (
              <g
                key={p.label}
                onMouseMove={(e) => {
                  const svgRect = (e.currentTarget.closest("svg") as SVGSVGElement).getBoundingClientRect();
                  showTooltip({
                    tooltipData: {
                      label: p.label,
                      estimate: p.estimate,
                      ci68: p.ci68,
                      ci95: p.ci95,
                      snr: p.snr,
                      suppressed: false,
                    },
                    tooltipLeft: e.clientX - svgRect.left + MARGIN.left,
                    tooltipTop: e.clientY - svgRect.top,
                  });
                }}
                onMouseLeave={hideTooltip}
                style={{ cursor: "default" }}
              >
                {/* Bar */}
                <Bar
                  x={x}
                  y={barY}
                  width={bw}
                  height={Math.max(barH, 1)}
                  fill={p.noiseDominates ? palette.barDominated : palette.barPrimary}
                  opacity={0.85}
                  rx={2}
                />

                {/* CI95 error bar — red, translucent */}
                <line
                  x1={cx}
                  x2={cx}
                  y1={ci95Hi}
                  y2={ci95Lo}
                  stroke={palette.ci95}
                  strokeWidth={2}
                  strokeOpacity={0.55}
                />
                {/* CI95 caps */}
                <line x1={cx - capW / 2} x2={cx + capW / 2} y1={ci95Hi} y2={ci95Hi} stroke={palette.ci95} strokeWidth={2} strokeOpacity={0.55} />
                <line x1={cx - capW / 2} x2={cx + capW / 2} y1={ci95Lo} y2={ci95Lo} stroke={palette.ci95} strokeWidth={2} strokeOpacity={0.55} />

                {/* CI68 error bar — orange, bold, clearly visible */}
                <line
                  x1={cx}
                  x2={cx}
                  y1={ci68Hi}
                  y2={ci68Lo}
                  stroke={palette.ci68}
                  strokeWidth={4}
                  strokeLinecap="round"
                  strokeOpacity={0.9}
                />
              </g>
            );
          })}

          <AxisLeft
            scale={yScale}
            numTicks={5}
            tickFormat={(v) => formatValue(v as number)}
            tickLabelProps={{ fontSize: 10, fill: palette.axisText, textAnchor: "end", dy: 3, dx: -4 }}
            stroke={palette.axis}
            tickStroke={palette.axis}
          />
          <AxisBottom
            top={innerHeight}
            scale={xScale}
            tickLabelProps={{ fontSize: 10, fill: palette.axisText, textAnchor: "middle", dy: 4 }}
            stroke={palette.axis}
            tickStroke={palette.axis}
          />
        </Group>
      </svg>

      {/* Column name label */}
      <div className="absolute top-1 left-16 text-xs text-gray-400 font-mono">
        {column}
      </div>

      {/* Legend */}
      <div className="flex items-center gap-4 px-2 pt-1 text-xs text-gray-500">
        <span className="flex items-center gap-1">
          <span className="inline-block w-3 h-0.5 bg-orange-400" />
          68% CI
        </span>
        <span className="flex items-center gap-1">
          <span className="inline-block w-3 h-0.5 bg-red-400" />
          95% CI
        </span>
        <span className="flex items-center gap-1">
          <span className="inline-block w-3 h-2.5 bg-blue-500 opacity-85 rounded-sm" />
          Estimate
        </span>
      </div>

      {tooltipOpen && tooltipData && (
        <TooltipWithBounds
          left={tooltipLeft}
          top={tooltipTop}
          style={{
            position: "absolute",
            background: palette.tooltipBg,
            color: palette.tooltipText,
            border: `1px solid ${palette.tooltipBorder}`,
            borderRadius: 6,
            padding: "8px 12px",
            fontSize: 12,
            boxShadow: "0 2px 8px rgba(0,0,0,0.25)",
            pointerEvents: "none",
          }}
        >
          <div className="font-medium mb-1" style={{ color: palette.tooltipText }}>
            {tooltipData.label}
          </div>
          <div style={{ color: palette.tooltipMuted }}>
            Estimate: <span className="font-mono font-semibold" style={{ color: palette.tooltipText }}>{formatValue(tooltipData.estimate)}</span>
          </div>
          <div style={{ color: palette.ci68 }}>
            68% CI: [{formatValue(tooltipData.ci68[0])}, {formatValue(tooltipData.ci68[1])}]
          </div>
          <div style={{ color: palette.ci95 }}>
            95% CI: [{formatValue(tooltipData.ci95[0])}, {formatValue(tooltipData.ci95[1])}]
          </div>
          <div className="mt-1" style={{ color: palette.tooltipMuted }}>
            SNR: {tooltipData.snr.toFixed(2)}
          </div>
        </TooltipWithBounds>
      )}
    </div>
  );
}
