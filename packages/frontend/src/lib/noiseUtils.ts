/**
 * noiseUtils.ts — the ONLY place in the frontend where CI absolute bounds are
 * created from ColumnNoiseMetadata half-widths.
 *
 * Rule: ColumnNoiseMetadata stores half-widths, not absolute bounds.
 * Every CI interval is [estimate - half_width, estimate + half_width].
 * Because the estimate differs per row, CI bounds differ per row.
 *
 * No other file may compute estimate ± half_width.
 */
import type { ColumnNoiseMetadata } from "shared/types";

/** 68% confidence interval for a single row's estimate. */
export function rowCI68(
  estimate: number,
  meta: ColumnNoiseMetadata
): [number, number] {
  return [estimate - meta.ci_half_width_68, estimate + meta.ci_half_width_68];
}

/** 95% confidence interval for a single row's estimate. */
export function rowCI95(
  estimate: number,
  meta: ColumnNoiseMetadata
): [number, number] {
  return [estimate - meta.ci_half_width_95, estimate + meta.ci_half_width_95];
}

/** 99% confidence interval for a single row's estimate. */
export function rowCI99(
  estimate: number,
  meta: ColumnNoiseMetadata
): [number, number] {
  return [estimate - meta.ci_half_width_99, estimate + meta.ci_half_width_99];
}
