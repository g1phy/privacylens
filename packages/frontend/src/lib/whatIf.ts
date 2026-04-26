/**
 * whatIf.ts — §13.4 What-If Console.
 *
 * Retrospective ε/mechanism audit. Given a `QueryDraft` the analyst
 * already ran, this module produces a {ε × mechanism} grid of
 * counterfactual drafts and a deterministic ranking once each has been
 * simulated.
 *
 * Design rules:
 *  1. Purity. No DOM, no fetch, no noise, no ε spend. Every function
 *     below takes its inputs and returns a plain object. The React
 *     hook (`useWhatIfGrid`) is the only place that talks to the
 *     network — and it exclusively uses the existing
 *     `/v1/queries/simulate` endpoint (ε = 0).
 *  2. Deterministic ranking. Efficiency = signal strength / ε. The
 *     Pareto-optimal cell is the one with the highest efficiency
 *     among cells whose CI is not noise-dominated. Ties are broken by
 *     smaller ε (cheaper wins) then Laplace over Gaussian (simpler
 *     mechanism wins) for stability across repeated runs.
 *  3. Reuses existing primitives. Variant draft construction goes
 *     through `updateDraft`, so the fingerprint, isValid, predicateSet,
 *     and δ-stripping rules stay honest.
 *
 * See frontend.md §13.4 for the spec.
 */

import type { QueryResultEnvelope, MechanismType } from "shared/types";
import type { DraftMechanism, QueryDraft } from "../types/query-draft";
import {
  DEFAULT_GAUSSIAN_DELTA,
  EPSILON_BINS,
  updateDraft,
} from "./queryDraft";

// ─── Grid shape ──────────────────────────────────────────────────────────────

/**
 * The ε values offered in the What-If grid. Mirrors the backend's accepted
 * bins — 0.1 and 0.5 are excluded because the backend reserves
 * EPSILON_TEST=0.5 for the noisy suppression threshold and rejects any
 * request that snaps to ≤ 0.5 with HTTP 400. Showing those columns would
 * mean every cell in them is a 4xx, not a noise comparison.
 */
export const WHATIF_EPSILONS: readonly number[] = [1.0, 2.0, 5.0, 10.0];

/**
 * Mechanisms offered as variant axes. `auto` is excluded: the whole
 * point of the grid is to let the analyst compare the two mass
 * mechanisms side-by-side — leaving dispatch to the backend defeats it.
 */
export const WHATIF_MECHANISMS: readonly Exclude<DraftMechanism, "auto">[] = [
  "laplace",
  "gaussian",
];

/** One cell coordinate — (ε, mechanism) pair. */
export interface WhatIfVariant {
  epsilon: number;
  mechanism: Exclude<DraftMechanism, "auto">;
}

/**
 * Stable string key for a variant — used by React lists and by the
 * grid cache. Laplace δ is irrelevant; Gaussian always folds in the
 * default δ because the grid doesn't let the analyst override it.
 */
export function variantKey(v: WhatIfVariant): string {
  return `${v.mechanism}@${v.epsilon.toFixed(2)}`;
}

/** The full variant grid — Cartesian product of ε × mechanism. */
export function buildVariantGrid(): WhatIfVariant[] {
  const out: WhatIfVariant[] = [];
  for (const mechanism of WHATIF_MECHANISMS) {
    for (const epsilon of WHATIF_EPSILONS) {
      out.push({ epsilon, mechanism });
    }
  }
  return out;
}

// ─── Variant draft construction ──────────────────────────────────────────────

/**
 * Produce a new `QueryDraft` that mirrors the baseline but overrides
 * (ε, mechanism). δ is re-derived: `updateDraft` strips it on Laplace
 * and defaults to `DEFAULT_GAUSSIAN_DELTA` on Gaussian — we pass it
 * explicitly so the behaviour is independent of the baseline draft's
 * history (e.g. a baseline that was Gaussian before and still carries
 * an old δ shouldn't leak it through).
 */
export function variantDraft(
  baseline: QueryDraft,
  variant: WhatIfVariant
): QueryDraft {
  return updateDraft(baseline, {
    epsilon: variant.epsilon,
    mechanism: variant.mechanism,
    delta: variant.mechanism === "gaussian" ? DEFAULT_GAUSSIAN_DELTA : undefined,
  });
}

// ─── Per-cell metrics ────────────────────────────────────────────────────────

/**
 * Aggregated per-cell metrics, extracted from a simulated
 * `QueryResultEnvelope`. All numbers are derivations of fields the
 * backend already published — no new noise, no resampling.
 *
 *   - `ciHalfWidth95`: the widest 95% CI across columns (worst column
 *     wins; same "shakiest axis" rule as the Trust Radar).
 *   - `snr`: minimum SNR across columns.
 *   - `noiseDominated`: true iff ANY column has `noise_dominates = true`.
 *   - `signalStrength`: ∈ [0, 1], = minSNR/(1+minSNR). Drives the
 *     ranking.
 *   - `efficiency`: signalStrength / ε. The Pareto score.
 */
export interface WhatIfMetrics {
  ciHalfWidth95: number;
  snr: number;
  noiseDominated: boolean;
  signalStrength: number;
  efficiency: number;
}

export function metricsFromEnvelope(
  envelope: QueryResultEnvelope
): WhatIfMetrics | null {
  const cols = Object.values(envelope.result?.noise_metadata.columns ?? {});
  if (cols.length === 0) return null;

  const halfWidths = cols
    .map((c) => c.ci_half_width_95)
    .filter((x) => Number.isFinite(x));
  const snrs = cols
    .map((c) => c.signal_to_noise_ratio)
    .filter((x) => Number.isFinite(x));
  if (halfWidths.length === 0 || snrs.length === 0) return null;

  const ciHalfWidth95 = Math.max(...halfWidths);
  const snr = Math.min(...snrs);
  const noiseDominated = cols.some((c) => c.noise_dominates);
  const signalStrength = snr > 0 ? snr / (1 + snr) : 0;

  // The envelope's privacy_accounting tells us the ε the backend
  // actually charged (i.e. `effective_epsilon`, after bin snapping).
  // If that's zero (impossible on simulate, but defensive) we fall
  // back to 1 so the ordering stays sane.
  const eps = envelope.privacy_accounting.effective_epsilon || 1;
  return {
    ciHalfWidth95,
    snr,
    noiseDominated,
    signalStrength,
    efficiency: signalStrength / eps,
  };
}

// ─── Ranking ─────────────────────────────────────────────────────────────────

/**
 * A cell bundles the variant identity, the simulation status, and —
 * once simulation completes — the extracted metrics. Ranking is
 * decoupled from the hook state: feed a list of cells in, get the same
 * list out decorated with `isMostEfficient` / `matchesBaseline`.
 */
export interface WhatIfCell {
  variant: WhatIfVariant;
  key: string;
  /** "pending" until the simulation resolves; "ready" or "error". */
  status: "pending" | "ready" | "error";
  metrics: WhatIfMetrics | null;
  /** Set from the baseline envelope — used to tag the cell "this is what you ran". */
  matchesBaseline?: boolean;
  /** Pareto-optimal by efficiency (set by `rankCells`). */
  isMostEfficient?: boolean;
  /** Short "why" hint for the cell badge — e.g. "noise-dominated". */
  warning?: string | null;
  /** Human-readable reason the simulation failed, if any. */
  errorMessage?: string | null;
}

/**
 * Decorate cells with `matchesBaseline` and `isMostEfficient`.
 *
 * Ties on efficiency are broken deterministically: smaller ε first
 * (cheaper wins), then Laplace before Gaussian (so the "simpler"
 * mechanism wins when both deliver identical efficiency at the same ε,
 * which can happen on pure counting queries where δ is irrelevant).
 */
export function rankCells(
  cells: WhatIfCell[],
  baseline: { epsilon: number; mechanism: MechanismType }
): WhatIfCell[] {
  const decorated = cells.map((c) => {
    const matchesBaseline =
      // Mechanism match ignores the "auto" case — baseline could have
      // been "auto" on the client before the backend resolved it to a
      // concrete mechanism. Compare against the resolved mechanism.
      c.variant.mechanism === baseline.mechanism &&
      Math.abs(c.variant.epsilon - baseline.epsilon) < 1e-9;
    return { ...c, matchesBaseline };
  });

  // Candidates: ready cells whose CI is not noise-dominated. We include
  // noise-dominated cells in the grid (so the analyst can see them) but
  // exclude them from the Pareto pick — "most efficient" shouldn't
  // point at a chart the reviewer can't trust.
  const candidates = decorated.filter(
    (c) => c.status === "ready" && c.metrics && !c.metrics.noiseDominated
  );
  if (candidates.length === 0) return decorated;

  let best = candidates[0];
  for (const c of candidates) {
    const bm = best.metrics!;
    const cm = c.metrics!;
    if (cm.efficiency > bm.efficiency) {
      best = c;
      continue;
    }
    if (cm.efficiency === bm.efficiency) {
      // Deterministic tiebreak: cheaper ε first.
      if (c.variant.epsilon < best.variant.epsilon) {
        best = c;
        continue;
      }
      if (
        c.variant.epsilon === best.variant.epsilon &&
        c.variant.mechanism === "laplace" &&
        best.variant.mechanism !== "laplace"
      ) {
        best = c;
      }
    }
  }

  return decorated.map((c) => ({
    ...c,
    isMostEfficient: c.key === best.key,
  }));
}

// ─── Narrated summary ────────────────────────────────────────────────────────

export interface WhatIfSummary {
  /** Baseline cell (the actual run). Null if the baseline isn't in the grid. */
  baselineKey: string | null;
  bestKey: string | null;
  /** Short natural-language line for the drawer header. */
  headline: string;
  /** Longer narrative. Empty when the grid is incomplete / degenerate. */
  detail: string;
}

/**
 * Natural-language summary of the grid. Falls back to a neutral
 * placeholder when either the baseline or the best cell is missing
 * (e.g. every simulation failed, or the baseline used a mechanism /
 * ε the grid doesn't cover — "auto" + ε=0.1 for example).
 */
export function summariseGrid(
  cells: WhatIfCell[],
  baseline: { epsilon: number; mechanism: MechanismType }
): WhatIfSummary {
  const baselineCell = cells.find((c) => c.matchesBaseline) ?? null;
  const bestCell = cells.find((c) => c.isMostEfficient) ?? null;

  if (!baselineCell || !bestCell || !baselineCell.metrics || !bestCell.metrics) {
    return {
      baselineKey: baselineCell?.key ?? null,
      bestKey: bestCell?.key ?? null,
      headline: "Counterfactual ε × mechanism grid",
      detail: "",
    };
  }

  if (baselineCell.key === bestCell.key) {
    return {
      baselineKey: baselineCell.key,
      bestKey: bestCell.key,
      headline: "Your choice was Pareto-optimal.",
      detail: `At ε=${baseline.epsilon} (${baseline.mechanism}), no cell in the grid delivers better efficiency (signal / ε).`,
    };
  }

  const bCi = baselineCell.metrics.ciHalfWidth95;
  const bestCi = bestCell.metrics.ciHalfWidth95;
  const widthDelta = bCi > 0 ? ((bCi - bestCi) / bCi) * 100 : 0;
  const costRatio =
    bestCell.variant.epsilon > 0
      ? baseline.epsilon / bestCell.variant.epsilon
      : 1;

  const directionCi =
    widthDelta > 0.5
      ? `${widthDelta.toFixed(0)}% tighter CI`
      : widthDelta < -0.5
      ? `${Math.abs(widthDelta).toFixed(0)}% wider CI`
      : "similar CI";
  const directionCost =
    costRatio > 1.1
      ? `at ${(1 / costRatio).toFixed(2)}× the ε cost`
      : costRatio < 0.9
      ? `at ${costRatio.toFixed(2)}× the ε cost`
      : "at the same ε cost";

  return {
    baselineKey: baselineCell.key,
    bestKey: bestCell.key,
    headline: `ε=${bestCell.variant.epsilon} (${bestCell.variant.mechanism}) would have been more efficient.`,
    detail: `You spent ε=${baseline.epsilon} on ${baseline.mechanism}; ε=${bestCell.variant.epsilon} on ${bestCell.variant.mechanism} would have given ${directionCi} ${directionCost}.`,
  };
}

// ─── Eligibility ─────────────────────────────────────────────────────────────

/**
 * Is a What-If audit available for this envelope / draft pair?
 *
 * Requires a client-side draft: the simulation endpoint takes SQL +
 * sensitivity hints, neither of which the server persists alongside
 * audit-sourced envelopes. If the draft isn't in the session cache, the
 * drawer renders a disabled state with a tooltip — same pattern as
 * Reopen in §13.1.
 */
export function canWhatIf(draft: QueryDraft | null): boolean {
  return draft !== null && draft.isValid;
}

// ─── Shared epsilon-bin reference ────────────────────────────────────────────
//
// Exported to let the UI render a "ε bins are snapped: request 0.7
// → server charges 1.0" caption without copying the bin list. The
// What-If grid itself uses values that already sit on bins, so snapping
// is a no-op inside the grid.
export const WHATIF_BIN_REFERENCE = EPSILON_BINS;
