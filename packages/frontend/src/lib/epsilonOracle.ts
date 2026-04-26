/**
 * epsilonOracle — pure analysis helpers for the ε Oracle UI.
 *
 * Given a simulation envelope, this module turns the per-column noise
 * metadata into three user-facing answers:
 *
 *   1. "How noisy will this result be?" — the worst-case 95% CI half-width
 *      across columns, plus a boolean "noise_dominates" flag.
 *   2. "What ε should I actually pick?" — a projection that scales each
 *      column's SNR linearly in ε (exact for Laplace / Gaussian at fixed
 *      sensitivity) and snaps the answer to the nearest discrete bin so the
 *      simulation cache is reusable.
 *   3. "Is there headroom?" — a straight comparison of effective_epsilon
 *      against budget.remaining.
 *
 * None of this is wire contract — the helpers are stateless and pure so
 * the UI test can exercise them without React.
 */
import type { QueryResultEnvelope, ColumnNoiseMetadata } from "shared/types";
import { EPSILON_BINS } from "./queryDraft";

/** Target SNR at which we declare a column "safe-enough". The backend's
 * noise_dominates heuristic is roughly SNR < 1, so SNR ≥ 3 gives a
 * comfortable margin without pushing analysts to spend ε unnecessarily. */
export const ORACLE_TARGET_SNR = 3.0;

export interface OracleForecast {
  /** Effective ε the simulation charges — always ≥ requested (cache-bin). */
  effectiveEpsilon: number;
  /** Worst (largest) 95% CI half-width across numeric columns. */
  worstCi95: number | null;
  /** Column whose SNR is lowest, or null if no columns. */
  worstColumn: string | null;
  /** Lowest SNR across columns (drives recommendation). Infinity when
   * the simulation has no noise_metadata (non-numeric aggregations). */
  worstSnr: number;
  /** Any column flagged noise_dominates by the backend. */
  noiseDominated: boolean;
  /** Budget remaining after this query runs. */
  budgetRemaining: number;
  /** Rough fraction of remaining budget this query will consume in [0, 1+]. */
  budgetImpactPct: number;
  /** Smallest EPSILON_BIN that would bring worst-case SNR to ORACLE_TARGET_SNR,
   * or null if the current ε already satisfies the target or no projection
   * is possible. */
  recommendedEpsilon: number | null;
  /** One-line human-readable verdict for the UI pill. */
  verdict: "sufficient" | "increase_epsilon" | "over_budget" | "insufficient_data";
}

/**
 * Project a column's SNR to a hypothetical ε. For Laplace and Gaussian the
 * noise scale is inversely proportional to ε (at fixed sensitivity), so the
 * SNR scales linearly. For the exponential mechanism this is not exactly
 * linear, but the oracle is advisory only — we use the same approximation
 * and surface the uncertainty_type separately.
 */
export function projectSnr(
  currentSnr: number,
  currentEpsilon: number,
  targetEpsilon: number
): number {
  if (currentEpsilon <= 0 || !Number.isFinite(currentSnr)) return currentSnr;
  return currentSnr * (targetEpsilon / currentEpsilon);
}

/**
 * Pick the smallest EPSILON_BINS entry whose projected worst-case SNR
 * meets ORACLE_TARGET_SNR. Returns null when the current ε already
 * satisfies the target (so the UI can say "sufficient") or when no bin
 * would (user must rewrite the query or raise the target).
 */
export function recommendEpsilonBin(
  worstSnr: number,
  currentEpsilon: number,
  target: number = ORACLE_TARGET_SNR
): number | null {
  if (!Number.isFinite(worstSnr) || worstSnr <= 0) return null;
  if (worstSnr >= target) return null; // already fine
  for (const bin of EPSILON_BINS) {
    if (bin <= currentEpsilon) continue; // never recommend a lower bin
    if (projectSnr(worstSnr, currentEpsilon, bin) >= target) return bin;
  }
  return null; // no bin helps — structural noise problem
}

function columnsArray(envelope: QueryResultEnvelope): Array<[string, ColumnNoiseMetadata]> {
  const cols = envelope.result?.noise_metadata.columns ?? {};
  return Object.entries(cols);
}

export function analyzeForecast(envelope: QueryResultEnvelope): OracleForecast {
  const cols = columnsArray(envelope);
  const acc = envelope.privacy_accounting;
  const budget = envelope.budget.global;

  // ── Worst-case column ──
  let worstSnr = Infinity;
  let worstCi95: number | null = null;
  let worstColumn: string | null = null;
  let noiseDominated = false;
  for (const [name, meta] of cols) {
    if (meta.noise_dominates) noiseDominated = true;
    if (meta.signal_to_noise_ratio < worstSnr) {
      worstSnr = meta.signal_to_noise_ratio;
      worstCi95 = meta.ci_half_width_95;
      worstColumn = name;
    }
  }

  // ── Budget ──
  const budgetImpactPct =
    budget.remaining > 0 ? acc.effective_epsilon / budget.remaining : 1;
  const overBudget = acc.effective_epsilon > budget.remaining;

  // ── Recommendation ──
  const recommended = recommendEpsilonBin(worstSnr, acc.effective_epsilon);

  // ── Verdict bucketing ──
  let verdict: OracleForecast["verdict"];
  if (overBudget) verdict = "over_budget";
  else if (cols.length === 0) verdict = "insufficient_data";
  else if (!noiseDominated && worstSnr >= ORACLE_TARGET_SNR) verdict = "sufficient";
  else verdict = "increase_epsilon";

  return {
    effectiveEpsilon: acc.effective_epsilon,
    worstCi95,
    worstColumn,
    worstSnr,
    noiseDominated,
    budgetRemaining: budget.remaining,
    budgetImpactPct,
    recommendedEpsilon: recommended,
    verdict,
  };
}
