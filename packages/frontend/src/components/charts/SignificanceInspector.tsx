/**
 * SignificanceInspector — interactive "is A actually bigger than B?" panel.
 *
 * Sits directly below the DP bar chart. The analyst picks two bars from the
 * dropdowns, we compute the posterior P(μ_A > μ_B) from the per-column
 * noise metadata (Laplace / Gaussian, whichever mechanism ran), and render
 * a verdict + probability + the math trace that produced it.
 *
 * This component does NOT re-query the backend. It consumes what's already
 * on the envelope: the per-row estimates and ColumnNoiseMetadata. See
 * `lib/significance.ts` for the underlying CDFs and `frontend.md` §12.2.
 *
 * Why this matters for thesis: the DP bar chart renders error bars, but
 * users routinely compare bars by eye and assume "clearly bigger" =
 * "actually bigger". With heavy-tailed Laplace noise this overclaims
 * confidence — this panel closes that gap with an explicit posterior.
 */
import { useMemo, useState } from "react";
import type { QueryResultEnvelope } from "shared/types";
import type { ChartDataPoint } from "../../lib/chartData";
import {
  computeSignificance,
  verdictCopy,
  type SignificanceVerdict,
} from "../../lib/significance";

interface SignificanceInspectorProps {
  envelope: QueryResultEnvelope;
  points: ChartDataPoint[];
  column: string;
}

function VerdictPill({ verdict }: { verdict: SignificanceVerdict }) {
  const { headline, tone } = verdictCopy(verdict);
  const colour =
    tone === "good"
      ? "bg-emerald-100 text-emerald-800 border-emerald-200"
      : tone === "warn"
      ? "bg-amber-100 text-amber-800 border-amber-200"
      : tone === "bad"
      ? "bg-rose-100 text-rose-800 border-rose-200"
      : "bg-gray-100 text-gray-700 border-gray-200";
  return (
    <span
      className={`text-xs border rounded-full px-2 py-0.5 font-medium ${colour}`}
      data-testid="significance-verdict"
    >
      {headline}
    </span>
  );
}

function ProbabilityBar({ p }: { p: number }) {
  if (!Number.isFinite(p)) return null;
  const pct = Math.max(0, Math.min(1, p)) * 100;
  return (
    <div className="flex items-center gap-2">
      <div className="flex-1 h-1.5 rounded-full bg-gray-100 overflow-hidden">
        <div
          className="h-full bg-gradient-to-r from-rose-400 via-amber-300 to-emerald-500"
          style={{ width: `${pct}%` }}
        />
      </div>
      <span className="font-mono text-xs text-gray-700 tabular-nums w-14 text-right">
        {pct.toFixed(1)}%
      </span>
    </div>
  );
}

export function SignificanceInspector({
  envelope,
  points,
  column,
}: SignificanceInspectorProps) {
  // Filter out suppressed rows — they have no real estimate to compare.
  const comparable = useMemo(
    () => points.filter((p) => !p.suppressed),
    [points]
  );

  // Need ≥ 2 non-suppressed bars to make a comparison meaningful.
  const [idxA, setIdxA] = useState(0);
  const [idxB, setIdxB] = useState(1);

  const meta = envelope.result?.noise_metadata.columns[column];

  // Clamp indices if the result set shrinks (e.g. user reruns with a narrower
  // WHERE clause). Reset to {0, 1} when necessary.
  const safeA = Math.min(idxA, comparable.length - 1);
  const safeB = Math.min(idxB, comparable.length - 1);

  const result = useMemo(() => {
    if (!meta || comparable.length < 2) return null;
    if (safeA < 0 || safeB < 0 || safeA === safeB) return null;
    return computeSignificance({
      estimateA: comparable[safeA].estimate,
      estimateB: comparable[safeB].estimate,
      meta,
    });
  }, [comparable, meta, safeA, safeB]);

  if (comparable.length < 2 || !meta) {
    return null;
  }

  return (
    <div
      className="mt-3 border border-indigo-200 bg-indigo-50/40 rounded-lg p-4 space-y-3"
      data-testid="significance-inspector"
    >
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <span className="text-sm font-semibold text-indigo-900">
            Significance Inspector
          </span>
          <span className="text-[10px] uppercase tracking-wide border rounded px-1.5 py-0.5 bg-white text-indigo-700 border-indigo-200 font-mono">
            {meta.mechanism}
          </span>
        </div>
        <span className="text-[11px] text-indigo-700/80">
          Is A truly larger than B, or is it just noise?
        </span>
      </div>

      <div className="grid grid-cols-[1fr_auto_1fr] gap-2 items-center">
        <label className="block">
          <span className="block text-[11px] uppercase tracking-wide text-gray-500 mb-1">
            Bar A
          </span>
          <select
            className="w-full text-xs border border-gray-300 rounded px-2 py-1 bg-white focus:ring-2 focus:ring-indigo-500 outline-none"
            value={safeA}
            onChange={(e) => setIdxA(Number(e.target.value))}
            data-testid="sig-select-a"
          >
            {comparable.map((p, i) => (
              <option key={`a-${i}`} value={i}>
                {p.label} — {p.estimate.toFixed(2)}
              </option>
            ))}
          </select>
        </label>
        <span className="text-gray-400 pt-5">vs</span>
        <label className="block">
          <span className="block text-[11px] uppercase tracking-wide text-gray-500 mb-1">
            Bar B
          </span>
          <select
            className="w-full text-xs border border-gray-300 rounded px-2 py-1 bg-white focus:ring-2 focus:ring-indigo-500 outline-none"
            value={safeB}
            onChange={(e) => setIdxB(Number(e.target.value))}
            data-testid="sig-select-b"
          >
            {comparable.map((p, i) => (
              <option key={`b-${i}`} value={i}>
                {p.label} — {p.estimate.toFixed(2)}
              </option>
            ))}
          </select>
        </label>
      </div>

      {safeA === safeB && (
        <p className="text-xs text-amber-700">
          Pick two different bars to compare.
        </p>
      )}

      {result && result.verdict === "indistinguishable" && (
        <div className="bg-white rounded-md border border-gray-200 p-3 text-xs text-gray-700">
          {result.fallbackReason}
        </div>
      )}

      {result && result.verdict !== "indistinguishable" && (
        <div className="bg-white rounded-md border border-gray-200 p-3 space-y-2">
          <div className="flex items-center justify-between">
            <VerdictPill verdict={result.verdict} />
            <span className="text-[11px] text-gray-500 font-mono">
              P(μ_A &gt; μ_B) ≈
            </span>
          </div>
          <ProbabilityBar p={result.probAGreaterB} />
          <div className="grid grid-cols-3 gap-2 text-[11px] text-gray-600 pt-1 border-t border-gray-100">
            <div>
              <div className="text-gray-400 uppercase tracking-wide">Observed Δ</div>
              <div className="font-mono text-gray-800">
                {result.observedDiff >= 0 ? "+" : ""}
                {result.observedDiff.toFixed(3)}
              </div>
            </div>
            <div>
              <div className="text-gray-400 uppercase tracking-wide">
                Noise scale
              </div>
              <div className="font-mono text-gray-800">
                {result.mechanism === "gaussian" ? "σ" : "b"} ={" "}
                {result.noiseScale.toFixed(3)}
              </div>
            </div>
            <div>
              <div className="text-gray-400 uppercase tracking-wide">
                Mechanism
              </div>
              <div className="font-mono text-gray-800">{result.mechanism}</div>
            </div>
          </div>
          <p className="text-[11px] text-gray-500 leading-relaxed pt-1">
            {result.mechanism === "gaussian" ? (
              <>
                Computed from Φ(Δ / (σ√2)) — the CDF of the difference of two
                independent Normal(0, σ) draws.
              </>
            ) : (
              <>
                Computed from the CDF of the difference of two iid Laplace(0, b)
                draws — accounts for the heavy tails the error bars alone hide.
              </>
            )}
          </p>
        </div>
      )}
    </div>
  );
}
