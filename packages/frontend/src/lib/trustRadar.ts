/**
 * trustRadar.ts — §13.3 Trust Radar.
 *
 * Pure scoring that compresses a `QueryResultEnvelope` into a
 * five-axis "trust profile" in [0, 1]:
 *
 *   1. signalStrength  — how much of the bar's value is signal vs noise
 *                        (derived from the minimum SNR across columns).
 *   2. ciTightness     — how tight the 95% CI is relative to the
 *                        estimate magnitude.
 *   3. attackCalm      — how free of active attack flags the result is.
 *   4. budgetEfficiency — how efficient this query's ε spend was vs
 *                         the session median.
 *   5. freshness       — whether the result is live (1) or from cache
 *                        (penalised by how old the cache is).
 *
 * The severity bucket (`radarSeverity`) collapses the axes to a
 * traffic-light colour used to fill the radar polygon:
 *   - green  : all axes ≥ 0.7         → publishable
 *   - amber  : any axis in [0.3, 0.7) → re-run at higher ε
 *   - red    : any axis < 0.3          → do not use
 *
 * Pure derivation — no additional DP composition, no new noise.
 */

import type {
  QueryResultEnvelope,
  ColumnNoiseMetadata,
} from "shared/types";

// ─── Axis shape ───────────────────────────────────────────────────────────────

export interface TrustAxes {
  signalStrength: number;
  ciTightness: number;
  attackCalm: number;
  budgetEfficiency: number;
  freshness: number;
  /** Labels for axes flagged "unavailable" — surfaced in tooltip. */
  unavailable: Set<keyof Omit<TrustAxes, "unavailable">>;
}

export type Severity = "green" | "amber" | "red";

export const AXIS_ORDER: (keyof Omit<TrustAxes, "unavailable">)[] = [
  "signalStrength",
  "ciTightness",
  "attackCalm",
  "budgetEfficiency",
  "freshness",
];

// Pretty names for tooltip text.
export const AXIS_LABELS: Record<keyof Omit<TrustAxes, "unavailable">, string> = {
  signalStrength: "Signal strength",
  ciTightness: "CI tightness",
  attackCalm: "Attack calm",
  budgetEfficiency: "Budget efficiency",
  freshness: "Freshness",
};

// ─── Utilities ────────────────────────────────────────────────────────────────

function clamp01(x: number): number {
  if (!Number.isFinite(x)) return 0;
  if (x < 0) return 0;
  if (x > 1) return 1;
  return x;
}

function median(xs: number[]): number {
  if (xs.length === 0) return 0;
  const sorted = [...xs].sort((a, b) => a - b);
  const mid = sorted.length >> 1;
  return sorted.length % 2 === 1
    ? sorted[mid]
    : (sorted[mid - 1] + sorted[mid]) / 2;
}

// ─── Axis scoring (pure, exported for tests) ──────────────────────────────────

/**
 * `1 − noise_share`. We use the *worst* column (min SNR) because a
 * chart is only as trustworthy as its shakiest axis — averaging would
 * hide a column with SNR < 1.
 *
 * noise_share ≈ 1/(1+SNR). SNR = ∞ (pristine) → share = 0 → score 1.
 * SNR = 1 (noise ≈ signal) → share = 0.5 → score 0.5.
 */
export function scoreSignalStrength(cols: ColumnNoiseMetadata[]): number {
  if (cols.length === 0) return 0;
  const snrs = cols.map((c) => c.signal_to_noise_ratio).filter(Number.isFinite);
  if (snrs.length === 0) return 0;
  const minSnr = Math.min(...snrs);
  if (minSnr <= 0) return 0;
  return clamp01(minSnr / (1 + minSnr));
}

/**
 * How tight the 95% CI is, relative to a representative value. We use
 * the column's CI half-width and compare it to a "scale" — either the
 * noise scale (if values are unknown) or an explicit typical value.
 *
 * For this score we take min_half / max_scale where max_scale is the
 * larger of the CI half-width and the noise scale; if the CI is small
 * relative to noise, tightness is high.
 *
 * Specifically: score = 1 − clamp(ci95_half / (|noise_scale| · 4), 0, 1)
 * Rationale: a "good" CI95 half-width is roughly 2·σ for Gaussian or
 * ~3·b for Laplace. Dividing by `4·σ` gives a 0–1 sensitivity scaled
 * by how many "widths" into the distribution the CI reaches.
 */
export function scoreCiTightness(cols: ColumnNoiseMetadata[]): number {
  if (cols.length === 0) return 0;
  const ratios = cols
    .map((c) => {
      const denom = 4 * Math.max(c.noise_scale, 1e-9);
      return c.ci_half_width_95 / denom;
    })
    .filter(Number.isFinite);
  if (ratios.length === 0) return 0;
  // The column with the widest CI dominates — same "shakiest axis"
  // reasoning as scoreSignalStrength.
  return clamp01(1 - Math.max(...ratios));
}

/**
 * How calm the envelope is w.r.t. attack flags. Each flag's severity
 * contributes; the worst flag dominates (max, not sum) so a single
 * critical flag drives the axis to zero regardless of volume.
 */
export function scoreAttackCalm(
  flags: QueryResultEnvelope["attack_flags"]
): number {
  if (flags.length === 0) return 1;
  const sev = flags.map((f) => {
    switch (f.severity) {
      case "critical":
        return 1.0;
      case "warning":
        return 0.6;
      default:
        return 0.2;
    }
  });
  return clamp01(1 - Math.max(...sev));
}

/**
 * Value-per-ε, normalised against the session median of the same metric.
 * We approximate "value" by signal strength · (1 − noise_share), so a
 * cheap query that was already noise-dominated does not get credit.
 *
 * Falls back to 0.5 (neutral) when there isn't enough session history
 * to establish a baseline.
 */
export function scoreBudgetEfficiency(
  envelope: QueryResultEnvelope,
  session: QueryResultEnvelope[]
): { score: number; available: boolean } {
  const epsSpent = envelope.privacy_accounting.epsilon_spent;
  if (epsSpent <= 0) return { score: 1, available: true };
  const ownSignal = envelopeSignal(envelope);
  const ownEff = ownSignal / epsSpent;

  const others = session.filter(
    (s) => s.query_id !== envelope.query_id && s.privacy_accounting.epsilon_spent > 0
  );
  if (others.length < 2) return { score: 0.5, available: false };

  const effSeries = others.map(
    (s) => envelopeSignal(s) / s.privacy_accounting.epsilon_spent
  );
  const med = median(effSeries);
  if (med <= 0) return { score: 0.5, available: false };
  // Map (ownEff / med) to (0, 1] via x / (1 + x).
  const ratio = ownEff / med;
  return { score: clamp01(ratio / (1 + ratio)), available: true };
}

function envelopeSignal(e: QueryResultEnvelope): number {
  const cols = Object.values(e.result?.noise_metadata.columns ?? {});
  return scoreSignalStrength(cols);
}

/**
 * Freshness. Live (non-cached, non-simulated) result = 1. Cached
 * result decays linearly from 1 to 0.3 as its expiry time approaches.
 * Simulated envelopes are neutral (0.6) — they're fresh but aren't
 * "real" evidence.
 */
export function scoreFreshness(
  envelope: QueryResultEnvelope,
  now: Date = new Date()
): number {
  if (envelope.simulated) return 0.6;
  if (!envelope.cached) return 1.0;
  if (!envelope.cache_expires_at) return 0.7;
  const expires = new Date(envelope.cache_expires_at).getTime();
  const remaining = expires - now.getTime();
  if (!Number.isFinite(remaining) || remaining <= 0) return 0.3;
  // Assume the original TTL was about 10 minutes. We don't know it
  // exactly from the envelope — this is an approximation used only
  // for the glyph, not for any privacy computation.
  const approxTtl = 10 * 60 * 1000;
  const pct = clamp01(remaining / approxTtl);
  return 0.3 + pct * 0.7;
}

// ─── Top-level ────────────────────────────────────────────────────────────────

export function computeTrustAxes(
  envelope: QueryResultEnvelope,
  session: QueryResultEnvelope[] = [],
  now: Date = new Date()
): TrustAxes {
  const unavailable = new Set<keyof Omit<TrustAxes, "unavailable">>();

  const cols = Object.values(envelope.result?.noise_metadata.columns ?? {});
  if (cols.length === 0) {
    unavailable.add("signalStrength");
    unavailable.add("ciTightness");
  }

  const signalStrength = cols.length ? scoreSignalStrength(cols) : 0;
  const ciTightness = cols.length ? scoreCiTightness(cols) : 0;
  const attackCalm = scoreAttackCalm(envelope.attack_flags);
  const eff = scoreBudgetEfficiency(envelope, session);
  const freshness = scoreFreshness(envelope, now);

  if (!eff.available) unavailable.add("budgetEfficiency");

  return {
    signalStrength,
    ciTightness,
    attackCalm,
    budgetEfficiency: eff.score,
    freshness,
    unavailable,
  };
}

/**
 * Collapse axes into a 3-way severity bucket. The bucket drives the
 * glyph fill colour and is what reviewers scan for first.
 *
 * Axes marked "unavailable" (e.g. budgetEfficiency on the first query
 * of a session) are skipped — their value is a neutral placeholder
 * (0.5), not a real signal, and including it would paint a pristine
 * first-of-session chart amber for no reason.
 */
export function radarSeverity(axes: TrustAxes): Severity {
  const vals = AXIS_ORDER.filter((k) => !axes.unavailable.has(k)).map(
    (k) => axes[k]
  );
  if (vals.length === 0) return "amber"; // everything unavailable → cautious
  if (vals.some((v) => v < 0.3)) return "red";
  if (vals.some((v) => v < 0.7)) return "amber";
  return "green";
}

/**
 * Name of the weakest axis — used as the tooltip headline on the
 * glyph. Skips axes marked unavailable (same reasoning as
 * `radarSeverity`). Breaks ties by AXIS_ORDER (left-to-right priority).
 */
export function weakestAxis(
  axes: TrustAxes
): keyof Omit<TrustAxes, "unavailable"> {
  let best: keyof Omit<TrustAxes, "unavailable"> = AXIS_ORDER[0];
  let bestVal = Infinity;
  for (const k of AXIS_ORDER) {
    if (axes.unavailable.has(k)) continue;
    if (axes[k] < bestVal) {
      bestVal = axes[k];
      best = k;
    }
  }
  return best;
}
