/**
 * significance.ts — posterior significance for noisy DP estimates.
 *
 * The question this module answers: given two noisy bars from the SAME
 * query (same mechanism, same scale b or σ, statistically independent noise
 * draws), how likely is it that the true μ₁ > μ₂?
 *
 * It never requests new noise, never charges ε, and never touches the
 * backend. Inputs are the per-column `ColumnNoiseMetadata` already present
 * on the envelope. See frontend.md §12.2 for the design doc.
 *
 * ──────────────────────────────────────────────────────────────────────────
 * Math notes
 * ──────────────────────────────────────────────────────────────────────────
 *
 * Observed z = X̂₁ − X̂₂, where X̂ᵢ = μᵢ + Nᵢ and N₁, N₂ are iid noise draws
 * from the DP mechanism. Under the flat-prior / Bayesian reading (or
 * equivalently: a frequentist confidence-interval test on μ₁ − μ₂), the
 * posterior is the distribution of Δ = (μ₁ − μ₂) | z_obs, which has the
 * same shape as the distribution of −(N₁ − N₂) shifted by z_obs. So:
 *
 *    P(μ₁ > μ₂ | z_obs) = P(N₂ − N₁ < z_obs)
 *                       = F_{diff}(z_obs)
 *
 * where F_{diff} is the CDF of the difference of two iid noise draws.
 *
 * For Laplace(0, b): N₂ − N₁ has the "asymmetric Laplace"-flavour density
 * but is symmetric, with CDF (Kotz, Kozubowski & Podgórski, 2001):
 *    F_diff(z) = 1 − ¼·(2 + z/b)·exp(−z/b),    z ≥ 0
 *    F_diff(z) = ¼·(2 − z/b)·exp(z/b),         z < 0
 * (Derivation: convolve two Laplace(0, b) PDFs; symmetry gives F(-z)=1-F(z).)
 *
 * For Gaussian(0, σ): N₂ − N₁ ~ Normal(0, σ√2), so
 *    F_diff(z) = Φ(z / (σ√2))
 * with Φ the standard normal CDF.
 *
 * For exponential-mechanism columns (`uncertainty_type === "range_bounded"`),
 * the outputs are categorical / argmax — "μ₁ > μ₂" isn't a meaningful
 * quantitative question. We return a degenerate "indistinguishable" result
 * and the caller renders an explainer instead of a probability.
 */
import type { ColumnNoiseMetadata, MechanismType } from "shared/types";

// ── Verdict taxonomy ─────────────────────────────────────────────────────────

export type SignificanceVerdict =
  | "likely_greater" // P ≥ 0.95
  | "leaning_greater" // 0.70 ≤ P < 0.95
  | "inconclusive" // 0.30 < P < 0.70
  | "leaning_lesser" // 0.05 < P ≤ 0.30
  | "likely_lesser" // P ≤ 0.05
  | "indistinguishable"; // range_bounded (exponential) or degenerate metadata

export interface SignificanceResult {
  /** Posterior P(μ_a > μ_b | observations). NaN for "indistinguishable". */
  probAGreaterB: number;
  /** Coarse bucket derived from `probAGreaterB`. */
  verdict: SignificanceVerdict;
  /** Observed difference x̂_a − x̂_b. */
  observedDiff: number;
  /** Scale parameter actually used (b for Laplace, σ for Gaussian). */
  noiseScale: number;
  /** Mechanism the math was run for (matches `meta.mechanism`). */
  mechanism: MechanismType;
  /**
   * Human-readable reason when we fall back to "indistinguishable". Empty
   * otherwise. Exposed so the UI can show the right explainer without
   * inspecting mechanism / uncertainty_type itself.
   */
  fallbackReason: string;
}

// ── Low-level distribution primitives ────────────────────────────────────────

/**
 * Abramowitz-Stegun 7.1.26 rational approximation for the error function.
 * Max absolute error ≈ 1.5e-7 — more than enough for a probability badge.
 * We avoid pulling in a statistics library for one function.
 */
function erf(x: number): number {
  const sign = x < 0 ? -1 : 1;
  const ax = Math.abs(x);
  const t = 1 / (1 + 0.3275911 * ax);
  const y =
    1 -
    ((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t +
      0.254829592) *
      t *
      Math.exp(-ax * ax);
  return sign * y;
}

/** Standard normal CDF Φ(z) via erf. */
export function normalCDF(z: number): number {
  return 0.5 * (1 + erf(z / Math.SQRT2));
}

/**
 * CDF of (N₁ − N₂) where N₁, N₂ ~ iid Laplace(0, b), for b > 0.
 * Analytic closed form; symmetric around 0.
 */
export function laplaceDiffCDF(z: number, b: number): number {
  if (b <= 0 || !Number.isFinite(b)) return z >= 0 ? 1 : 0;
  const u = z / b;
  if (u >= 0) {
    return 1 - 0.25 * (2 + u) * Math.exp(-u);
  }
  return 0.25 * (2 - u) * Math.exp(u);
}

/**
 * CDF of (N₁ − N₂) where N₁, N₂ ~ iid Normal(0, σ), for σ > 0.
 * Difference of independent normals has variance 2σ².
 */
export function gaussianDiffCDF(z: number, sigma: number): number {
  if (sigma <= 0 || !Number.isFinite(sigma)) return z >= 0 ? 1 : 0;
  return normalCDF(z / (sigma * Math.SQRT2));
}

// ── Verdict bucketing ────────────────────────────────────────────────────────

export function verdictFromProbability(p: number): SignificanceVerdict {
  if (!Number.isFinite(p)) return "indistinguishable";
  if (p >= 0.95) return "likely_greater";
  if (p >= 0.7) return "leaning_greater";
  if (p <= 0.05) return "likely_lesser";
  if (p <= 0.3) return "leaning_lesser";
  return "inconclusive";
}

// ── Public API ───────────────────────────────────────────────────────────────

export interface ComputeSignificanceArgs {
  estimateA: number;
  estimateB: number;
  /** Per-column metadata from the same result. Both rows must share it. */
  meta: ColumnNoiseMetadata;
}

/**
 * Compute P(μ_A > μ_B | observations) for two rows from the same query.
 *
 * Contract:
 *  - Inputs come from the SAME query result — so both rows share
 *    `meta.noise_scale`, `meta.mechanism`, `meta.uncertainty_type`.
 *  - Returns "indistinguishable" when the mechanism's uncertainty is
 *    range-bounded (exponential mechanism) — numerical difference of
 *    ranked argmax scores isn't a well-posed probabilistic comparison.
 *  - Returns "indistinguishable" when noise_scale ≤ 0 or non-finite
 *    (pathological metadata — don't pretend to know).
 *
 * Safe to call in a render loop — pure, sub-microsecond, no allocations
 * beyond the single result object.
 */
export function computeSignificance(
  args: ComputeSignificanceArgs
): SignificanceResult {
  const { estimateA, estimateB, meta } = args;
  const observedDiff = estimateA - estimateB;
  const mechanism = meta.mechanism;
  const noiseScale = meta.noise_scale;

  // Range-bounded uncertainty (exponential mechanism → argmax selection).
  // Difference-of-scores interpretation doesn't apply.
  if (meta.uncertainty_type === "range_bounded" || mechanism === "exponential") {
    return {
      probAGreaterB: Number.NaN,
      verdict: "indistinguishable",
      observedDiff,
      noiseScale,
      mechanism,
      fallbackReason:
        "Exponential mechanism: result is a selected category, not a measurement — pairwise significance is undefined.",
    };
  }

  if (!Number.isFinite(noiseScale) || noiseScale <= 0) {
    return {
      probAGreaterB: Number.NaN,
      verdict: "indistinguishable",
      observedDiff,
      noiseScale,
      mechanism,
      fallbackReason: "Missing or zero noise scale — cannot compute posterior.",
    };
  }

  let p: number;
  if (mechanism === "gaussian") {
    p = gaussianDiffCDF(observedDiff, noiseScale);
  } else {
    // Default to Laplace for unknown / "laplace" mechanism labels. The
    // `laplace` case is by far the common one; defaulting keeps us honest
    // when the backend adds a new label before we update the frontend.
    p = laplaceDiffCDF(observedDiff, noiseScale);
  }

  // Clamp away from {0, 1} to avoid rendering "100%" from floating-point
  // slop when the observed diff is modest. 6-nine cap matches what the UI
  // can meaningfully show.
  const clamped = Math.min(Math.max(p, 1e-6), 1 - 1e-6);

  return {
    probAGreaterB: clamped,
    verdict: verdictFromProbability(clamped),
    observedDiff,
    noiseScale,
    mechanism,
    fallbackReason: "",
  };
}

// ── Copy helpers (used by the inspector component) ───────────────────────────

const VERDICT_COPY: Record<SignificanceVerdict, { headline: string; tone: "good" | "warn" | "bad" | "neutral" }> = {
  likely_greater: { headline: "A is likely greater", tone: "good" },
  leaning_greater: { headline: "A is leaning greater", tone: "good" },
  inconclusive: { headline: "Inconclusive", tone: "warn" },
  leaning_lesser: { headline: "B is leaning greater", tone: "warn" },
  likely_lesser: { headline: "B is likely greater", tone: "bad" },
  indistinguishable: { headline: "Not comparable", tone: "neutral" },
};

export function verdictCopy(v: SignificanceVerdict): {
  headline: string;
  tone: "good" | "warn" | "bad" | "neutral";
} {
  return VERDICT_COPY[v];
}
