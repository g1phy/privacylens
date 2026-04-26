/**
 * noiseSampling.ts — §13.2 Noise Sandbox.
 *
 * Client-side samplers for Laplace(0, σ) and Gaussian(0, σ) centred on
 * the published estimate. Used only to render a cloud of posterior
 * "what the noise *could* have drawn" ghosts around each bar. None of
 * this sampling ever leaves the browser or affects the ε-ledger — it
 * is strictly a visualisation aid over `ColumnNoiseMetadata.noise_scale`
 * that the backend already published.
 *
 * A deterministic PRNG (splitmix32) seeded by the bar label + reroll
 * counter gives the sandbox stable re-renders between interactions:
 *   - the same (seed, label, sigma, n) tuple always produces the same
 *     cloud, which keeps the UI still while React re-renders for
 *     unrelated reasons;
 *   - pressing "Reroll" increments the seed, redrawing a fresh cloud.
 *
 * Statistical notes:
 *   - Laplace is sampled via inverse-CDF from u ∈ (−0.5, 0.5), which
 *     matches what the DP engine does on the backend.
 *   - Gaussian uses Box-Muller; we throw away one of the two normal
 *     deviates per call to keep the code branch-free.
 *   - We treat `noise_scale` as σ for Laplace (the canonical `b`
 *     parameter — CI68 half-width ≈ 1.099·b) and as σ for Gaussian.
 *     The caller is responsible for passing the right scale; the
 *     envelope's `mechanism_used` field tells it which to use.
 */

// ─── Deterministic PRNG ───────────────────────────────────────────────────────

/**
 * splitmix32 — a tiny, fast PRNG with excellent statistical properties
 * at the scale we need (a few hundred samples). State is a single uint.
 *
 * We use it instead of Math.random because:
 *   1. Reproducibility: same seed → same sequence → stable
 *      visualisation when React re-renders.
 *   2. Tests can assert on exact numeric outputs.
 */
export function splitmix32(seed: number): () => number {
  // Normalise to uint32.
  let state = seed | 0;
  return () => {
    state = (state + 0x9e3779b9) | 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 16), 0x21f0aaad);
    t = Math.imul(t ^ (t >>> 15), 0x735a2d97);
    t = t ^ (t >>> 15);
    // Map to (0, 1). We never return 0 or 1 exactly — critical for
    // both Laplace (log(0)) and Gaussian (sqrt(-2·log(0))).
    return ((t >>> 0) + 1) / 4294967297;
  };
}

/**
 * Build a scalar seed from a label string + a reroll counter. Cheap
 * FNV-1a; we don't need cryptographic strength here.
 */
export function seedFrom(label: string, reroll: number): number {
  let hash = 0x811c9dc5;
  for (let i = 0; i < label.length; i++) {
    hash ^= label.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  hash ^= reroll | 0;
  hash = Math.imul(hash, 0x01000193);
  return hash | 0;
}

// ─── Univariate draws ─────────────────────────────────────────────────────────

/**
 * One draw from Laplace(0, b). Inverse-CDF:
 *   x = -b · sign(u) · ln(1 - 2|u|),  u ~ Uniform(-0.5, 0.5)
 */
export function sampleLaplace(rng: () => number, scale: number): number {
  if (scale <= 0) return 0;
  const u = rng() - 0.5;
  const sign = u < 0 ? -1 : 1;
  const mag = 1 - 2 * Math.abs(u);
  // mag is in (0, 1]; log(1) = 0 → fine. log(0) can't happen because
  // splitmix32 never returns exactly 0 or 1.
  return -scale * sign * Math.log(mag);
}

/**
 * One draw from Gaussian(0, σ). Box-Muller, keeping only z0.
 */
export function sampleGaussian(rng: () => number, sigma: number): number {
  if (sigma <= 0) return 0;
  const u1 = rng();
  const u2 = rng();
  const r = Math.sqrt(-2 * Math.log(u1));
  return sigma * r * Math.cos(2 * Math.PI * u2);
}

// ─── Cloud builder ────────────────────────────────────────────────────────────

export type SandboxMechanism = "laplace" | "gaussian";

export interface SandboxSampleRequest {
  /** Bar label — used as part of the PRNG seed so different bars vary. */
  label: string;
  /** The point estimate displayed for this bar; samples are centred on it. */
  estimate: number;
  /** Per-bar noise scale (σ for Gaussian, b for Laplace). */
  noiseScale: number;
  /** Which mechanism to draw from. */
  mechanism: SandboxMechanism;
  /** How many ghost samples to draw for this bar. */
  count: number;
  /** Reroll counter. Same integer → identical cloud. */
  reroll: number;
  /** Optional epsilon rescale factor (1.0 means "as published"). */
  epsilonScale?: number;
}

/**
 * Produce a cloud of {estimate + noise} samples for one bar.
 *
 * The `epsilonScale` lever is the sandbox's key affordance: it lets
 * analysts preview *"what would this chart look like at 0.1× or 5× of
 * the ε I just paid?"* without spending any budget. Since σ ∝ 1/ε for
 * both Laplace and Gaussian at fixed sensitivity, scaling ε by `k`
 * scales σ by `1/k`. The `count` stays fixed so the visual density is
 * comparable across slider positions.
 */
export function sampleCloud(req: SandboxSampleRequest): number[] {
  const {
    label,
    estimate,
    noiseScale,
    mechanism,
    count,
    reroll,
    epsilonScale = 1,
  } = req;

  if (count <= 0 || noiseScale <= 0) return [];

  const effectiveScale = noiseScale / Math.max(epsilonScale, 1e-9);
  const rng = splitmix32(seedFrom(label, reroll));
  const draw =
    mechanism === "gaussian"
      ? () => sampleGaussian(rng, effectiveScale)
      : () => sampleLaplace(rng, effectiveScale);

  const out = new Array<number>(count);
  for (let i = 0; i < count; i++) {
    out[i] = estimate + draw();
  }
  return out;
}

// ─── Mechanism coercion ───────────────────────────────────────────────────────

/**
 * Coerce the envelope's reported mechanism into one of the two
 * sandbox-supported shapes. Exponential / range-bounded results do not
 * support additive cloud sampling — those render with a disabled
 * sandbox toggle and an info tooltip; see `isSandboxSupported`.
 */
export function toSandboxMechanism(
  reported: string | null | undefined
): SandboxMechanism | null {
  if (!reported) return null;
  const r = reported.toLowerCase();
  if (r.includes("gauss")) return "gaussian";
  if (r.includes("laplace")) return "laplace";
  return null;
}

/**
 * True when it's meaningful to draw a sandbox cloud. Callers still
 * have to render *some* affordance for unsupported results — usually
 * a disabled toggle plus an explainer — so this function is kept
 * separate from the sampler itself.
 */
export function isSandboxSupported(uncertaintyType: string | null | undefined): boolean {
  if (!uncertaintyType) return true;
  // `range_bounded` is used by the exponential mechanism and encodes
  // deterministic bounds; additive noise sampling doesn't fit there.
  return uncertaintyType !== "range_bounded";
}
