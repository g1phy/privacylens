/**
 * chartData.ts — transforms a QueryResultEnvelope into chart-ready data.
 *
 * CI bounds are computed here by calling noiseUtils, which keeps the
 * computation in one place and makes it easy to test.
 */
import type { QueryResultEnvelope } from "shared/types";
import { rowCI68, rowCI95, rowCI99 } from "./noiseUtils";

export interface ChartDataPoint {
  /** Label for the x-axis, built from the group_key values. */
  label: string;
  /** The noisy point estimate (0 when suppressed). */
  estimate: number;
  /** 68% CI absolute bounds — [lower, upper]. [0,0] when suppressed. */
  ci68: [number, number];
  /** 95% CI absolute bounds. [0,0] when suppressed. */
  ci95: [number, number];
  /** 99% CI absolute bounds. [0,0] when suppressed. */
  ci99: [number, number];
  /** Signal-to-noise ratio from column metadata. */
  snr: number;
  /** True when SNR < 1 (noise is larger than the estimate). */
  noiseDominates: boolean;
  /** Whether this group was suppressed by the server. */
  suppressed: boolean;
  /** Reason for suppression, or null. */
  suppressionReason: string | null;
  /** Noise level classification from the result row. */
  noiseLevel: string;
}

/**
 * Build chart-ready data for `column` from a result envelope.
 *
 * @param envelope - The full query result envelope.
 * @param column   - The value column to chart (must exist in noise_metadata.columns).
 * @returns Array of chart data points, one per result row. Empty when no result.
 * @throws Error when `column` has no noise metadata (programming error).
 */
export function buildChartData(
  envelope: QueryResultEnvelope,
  column: string
): ChartDataPoint[] {
  const result = envelope.result;
  if (!result || result.rows.length === 0) return [];

  const meta = result.noise_metadata.columns[column];
  if (!meta) {
    throw new Error(
      `buildChartData: no noise metadata for column "${column}". ` +
        `Available: ${Object.keys(result.noise_metadata.columns).join(", ")}`
    );
  }

  return result.rows.map((row): ChartDataPoint => {
    const label = Object.values(row.group_key).join(", ");

    if (row.suppressed) {
      return {
        label,
        estimate: 0,
        ci68: [0, 0],
        ci95: [0, 0],
        ci99: [0, 0],
        snr: meta.signal_to_noise_ratio,
        noiseDominates: meta.noise_dominates,
        suppressed: true,
        suppressionReason: row.suppression_reason,
        noiseLevel: row.noise_level,
      };
    }

    const estimate = row.values[column] ?? 0;

    return {
      label,
      estimate,
      ci68: rowCI68(estimate, meta),
      ci95: rowCI95(estimate, meta),
      ci99: rowCI99(estimate, meta),
      snr: meta.signal_to_noise_ratio,
      noiseDominates: meta.noise_dominates,
      suppressed: false,
      suppressionReason: null,
      noiseLevel: row.noise_level,
    };
  });
}

/**
 * Pick the first value column in the noise metadata, or null if no result.
 * Used to auto-select a column for charting when the caller doesn't specify one.
 */
export function pickDefaultColumn(envelope: QueryResultEnvelope): string | null {
  const cols = Object.keys(envelope.result?.noise_metadata.columns ?? {});
  return cols[0] ?? null;
}
