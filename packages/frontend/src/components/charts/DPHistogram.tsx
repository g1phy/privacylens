/**
 * DPHistogram — bar chart variant for histogram aggregation results.
 *
 * Treats the group_key as numeric bin labels ordered left-to-right.
 * Functionally identical to DPBarChart but uses a narrower gap between bars
 * to convey the continuous nature of histogram bins.
 */

import { useMemo, useId } from "react";
import { scaleBand, scaleLinear } from "@visx/scale";
import { AxisBottom, AxisLeft } from "@visx/axis";
import { Bar } from "@visx/shape";
import { Group } from "@visx/group";
import { useTooltip, TooltipWithBounds } from "@visx/tooltip";
import type { ChartDataPoint } from "../../lib/chartData";
import { useChartPalette } from "../../lib/chartTheme";

interface DPHistogramProps {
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
  ci95: [number, number];
  snr: number;
}

export function DPHistogram({
  points,
  column,
  width = 600,
  height = 320,
}: DPHistogramProps) {
  const patternId = useId().replace(/:/g, "_");
  const palette = useChartPalette();
  const { showTooltip, hideTooltip, tooltipData, tooltipLeft, tooltipTop, tooltipOpen } =
    useTooltip<TooltipData>();

  const innerWidth = width - MARGIN.left - MARGIN.right;
  const innerHeight = height - MARGIN.top - MARGIN.bottom;

  const { xScale, yScale } = useMemo(() => {
    const labels = points.map((p) => p.label);

    const allHigh = points.map((p) => (p.suppressed ? 0 : p.ci99[1]));
    const rawMax = Math.max(0, ...allHigh);
    const pad = rawMax * 0.1 || 10;

    const xScale = scaleBand({
      domain: labels,
      range: [0, innerWidth],
      padding: 0.05,   // tight gap for histogram feel
    });

    const yScale = scaleLinear({
      domain: [0, rawMax + pad],
      range: [innerHeight, 0],
      nice: true,
    });

    return { xScale, yScale };
  }, [points, innerWidth, innerHeight]);

  return (
    <div className="relative select-none">
      <svg width={width} height={height}>
        <defs>
          <pattern
            id={patternId}
            width={6}
            height={6}
            patternUnits="userSpaceOnUse"
            patternTransform="rotate(45)"
          >
            <line x1={0} y1={0} x2={0} y2={6} stroke={palette.suppressedBorder} strokeWidth={2} />
          </pattern>
        </defs>

        <Group left={MARGIN.left} top={MARGIN.top}>
          {points.map((p) => {
            const x = xScale(p.label) ?? 0;
            const bw = xScale.bandwidth();
            const cx = x + bw / 2;

            if (p.suppressed) {
              return (
                <g key={p.label}>
                  <Bar
                    x={x}
                    y={innerHeight * 0.2}
                    width={bw}
                    height={innerHeight * 0.8}
                    fill={`url(#${patternId})`}
                    opacity={0.4}
                  />
                  <text x={cx} y={innerHeight / 2} textAnchor="middle" fontSize={12} fill={palette.mutedText}>
                    ⊘
                  </text>
                </g>
              );
            }

            const estimateY = yScale(p.estimate);
            const barH = innerHeight - estimateY;

            const ci95Hi = yScale(p.ci95[1]);
            const ci95Lo = yScale(p.ci95[0]);
            const ci68Hi = yScale(p.ci68[1]);
            const ci68Lo = yScale(p.ci68[0]);
            const capW = bw * 0.3;

            return (
              <g
                key={p.label}
                onMouseMove={(e) => {
                  const svgRect = (e.currentTarget.closest("svg") as SVGSVGElement).getBoundingClientRect();
                  showTooltip({
                    tooltipData: { label: p.label, estimate: p.estimate, ci95: p.ci95, snr: p.snr },
                    tooltipLeft: e.clientX - svgRect.left + MARGIN.left,
                    tooltipTop: e.clientY - svgRect.top,
                  });
                }}
                onMouseLeave={hideTooltip}
                style={{ cursor: "default" }}
              >
                <Bar
                  x={x}
                  y={estimateY}
                  width={bw}
                  height={Math.max(barH, 1)}
                  fill={p.noiseDominates ? palette.barDominated : palette.histogram}
                  opacity={0.8}
                />
                <line x1={cx} x2={cx} y1={ci95Hi} y2={ci95Lo} stroke={palette.ci95} strokeWidth={1.5} />
                <line x1={cx - capW / 2} x2={cx + capW / 2} y1={ci95Hi} y2={ci95Hi} stroke={palette.ci95} strokeWidth={1.5} />
                <line x1={cx - capW / 2} x2={cx + capW / 2} y1={ci95Lo} y2={ci95Lo} stroke={palette.ci95} strokeWidth={1.5} />
                <line x1={cx} x2={cx} y1={ci68Hi} y2={ci68Lo} stroke={palette.ci68} strokeWidth={3} strokeLinecap="round" />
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

      <div className="absolute top-1 left-16 text-xs text-gray-400 font-mono">{column}</div>

      <div className="flex items-center gap-4 px-2 pt-1 text-xs text-gray-500">
        <span className="flex items-center gap-1">
          <span className="inline-block w-3 h-0.5 bg-orange-400" />
          68% CI
        </span>
        <span className="flex items-center gap-1">
          <span className="inline-block w-3 h-0.5 bg-red-400" />
          95% CI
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
          <div className="font-medium mb-1" style={{ color: palette.tooltipText }}>{tooltipData.label}</div>
          <div style={{ color: palette.tooltipMuted }}>
            Count: <span className="font-mono font-semibold" style={{ color: palette.tooltipText }}>{formatValue(tooltipData.estimate)}</span>
          </div>
          <div style={{ color: palette.ci95 }}>95% CI: [{formatValue(tooltipData.ci95[0])}, {formatValue(tooltipData.ci95[1])}]</div>
          <div className="mt-1" style={{ color: palette.tooltipMuted }}>SNR: {tooltipData.snr.toFixed(2)}</div>
        </TooltipWithBounds>
      )}
    </div>
  );
}
