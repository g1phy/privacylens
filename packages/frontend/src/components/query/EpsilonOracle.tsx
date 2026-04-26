/**
 * EpsilonOracle — forecast panel that sits under the EpsilonSlider.
 *
 * It turns the (free) simulation envelope into actionable guidance:
 *   • how noisy this query will be at the current ε
 *   • whether it fits the remaining budget
 *   • what ε bin would be "sufficient" for the worst-case column,
 *     with a one-click "Snap to recommended ε" button.
 *
 * All heavy lifting is in lib/epsilonOracle.ts. This component is just
 * presentation + two callback buttons (simulate / snap).
 */
import { analyzeForecast, ORACLE_TARGET_SNR } from "../../lib/epsilonOracle";
import type { QueryResultEnvelope } from "shared/types";

export interface EpsilonOracleProps {
  /** Simulation envelope from useSimulateQuery, or null before a simulate
   * has been requested / while one is in flight. */
  envelope: QueryResultEnvelope | null;
  /** Currently selected ε (to compare against the recommended bin). */
  epsilon: number;
  /** Called when the user clicks "Simulate" from the panel. */
  onRequestSimulate: () => void;
  /** Called when the user accepts the recommendation. */
  onSnapEpsilon: (nextEpsilon: number) => void;
  /** True when a simulate query is currently in flight. */
  isSimulating?: boolean;
  /** The draft must be valid to simulate; mirrored here so the panel can
   * gate its own simulate button. */
  canSimulate?: boolean;
}

function verdictStyle(
  v: ReturnType<typeof analyzeForecast>["verdict"]
): { label: string; cls: string } {
  switch (v) {
    case "sufficient":
      return {
        label: "Sufficient",
        cls: "bg-emerald-50 text-emerald-700 border-emerald-200",
      };
    case "increase_epsilon":
      return {
        label: "Increase ε",
        cls: "bg-amber-50 text-amber-700 border-amber-200",
      };
    case "over_budget":
      return {
        label: "Over budget",
        cls: "bg-red-50 text-red-700 border-red-200",
      };
    case "insufficient_data":
      return {
        label: "Not enough data",
        cls: "bg-gray-50 text-gray-600 border-gray-200",
      };
  }
}

function fmt(n: number | null, digits = 3): string {
  if (n === null || !Number.isFinite(n)) return "—";
  if (Math.abs(n) >= 1000) return n.toFixed(0);
  return n.toFixed(digits);
}

export function EpsilonOracle({
  envelope,
  epsilon,
  onRequestSimulate,
  onSnapEpsilon,
  isSimulating = false,
  canSimulate = true,
}: EpsilonOracleProps) {
  // ── Empty state: no simulation yet ──
  if (!envelope) {
    return (
      <div
        className="mt-2 border border-indigo-100 bg-indigo-50/40 rounded-md p-3 text-xs space-y-2"
        data-testid="epsilon-oracle"
      >
        <div className="flex items-center justify-between">
          <span className="font-semibold text-indigo-900">ε Oracle</span>
          <span className="text-[10px] text-indigo-500 uppercase tracking-wide">
            forecast
          </span>
        </div>
        <p className="text-indigo-800 leading-relaxed">
          Run a free simulation to forecast noise, budget impact, and a
          recommended ε.
        </p>
        <button
          type="button"
          onClick={onRequestSimulate}
          disabled={!canSimulate || isSimulating}
          className="w-full bg-white border border-indigo-300 text-indigo-700 hover:bg-indigo-100 disabled:opacity-40 disabled:cursor-not-allowed rounded px-2 py-1.5 text-xs font-medium transition-colors"
          data-testid="oracle-simulate-btn"
        >
          {isSimulating ? "Simulating…" : "Simulate to forecast"}
        </button>
      </div>
    );
  }

  const f = analyzeForecast(envelope);
  const style = verdictStyle(f.verdict);
  const canSnap =
    f.recommendedEpsilon !== null && f.recommendedEpsilon !== epsilon;

  return (
    <div
      className="mt-2 border border-indigo-200 bg-indigo-50/40 rounded-md p-3 text-xs space-y-2"
      data-testid="epsilon-oracle"
    >
      {/* Header */}
      <div className="flex items-center justify-between">
        <span className="font-semibold text-indigo-900">ε Oracle</span>
        <span
          className={`text-[10px] border rounded px-1.5 py-0.5 font-medium uppercase tracking-wide ${style.cls}`}
          data-testid="oracle-verdict"
        >
          {style.label}
        </span>
      </div>

      {/* Forecast grid */}
      <div className="grid grid-cols-2 gap-2">
        <div className="bg-white/70 border border-indigo-100 rounded p-2">
          <div className="text-[10px] text-indigo-700 uppercase tracking-wide">
            Effective ε
          </div>
          <div className="font-mono text-indigo-900 font-medium">
            {fmt(f.effectiveEpsilon)}
          </div>
        </div>
        <div className="bg-white/70 border border-indigo-100 rounded p-2">
          <div className="text-[10px] text-indigo-700 uppercase tracking-wide">
            95% CI (worst)
          </div>
          <div
            className="font-mono text-indigo-900 font-medium"
            data-testid="oracle-ci95"
          >
            ±{fmt(f.worstCi95, 2)}
          </div>
        </div>
        <div className="bg-white/70 border border-indigo-100 rounded p-2">
          <div className="text-[10px] text-indigo-700 uppercase tracking-wide">
            Worst SNR
          </div>
          <div
            className={`font-mono font-medium ${
              f.worstSnr < 1
                ? "text-red-700"
                : f.worstSnr < ORACLE_TARGET_SNR
                ? "text-amber-700"
                : "text-emerald-700"
            }`}
            data-testid="oracle-snr"
          >
            {Number.isFinite(f.worstSnr) ? f.worstSnr.toFixed(2) : "—"}
            {f.noiseDominated && (
              <span className="ml-1 text-[10px] text-red-700">noise-dominated</span>
            )}
          </div>
        </div>
        <div className="bg-white/70 border border-indigo-100 rounded p-2">
          <div className="text-[10px] text-indigo-700 uppercase tracking-wide">
            Budget impact
          </div>
          <div className="font-mono text-indigo-900 font-medium">
            {(f.budgetImpactPct * 100).toFixed(0)}%
            <span className="ml-1 text-[10px] text-indigo-500">
              of {fmt(f.budgetRemaining)}ε
            </span>
          </div>
        </div>
      </div>

      {/* Worst column chip */}
      {f.worstColumn && (
        <div className="text-[11px] text-indigo-700">
          Weakest column:{" "}
          <span className="font-mono text-indigo-900">{f.worstColumn}</span>
        </div>
      )}

      {/* Recommendation */}
      {f.verdict === "sufficient" && (
        <p className="text-[11px] text-emerald-700 leading-relaxed">
          Forecast SNR ≥ {ORACLE_TARGET_SNR}. Current ε is enough for this
          query; spending more burns budget without materially sharper
          estimates.
        </p>
      )}
      {f.verdict === "increase_epsilon" && f.recommendedEpsilon !== null && (
        <div className="space-y-1.5">
          <p className="text-[11px] text-amber-800 leading-relaxed">
            Forecast is noisy (target SNR ≥ {ORACLE_TARGET_SNR}). Snap to
            ε = <strong>{f.recommendedEpsilon.toFixed(2)}</strong> to clear
            the worst column.
          </p>
          <button
            type="button"
            onClick={() => onSnapEpsilon(f.recommendedEpsilon!)}
            disabled={!canSnap}
            className="w-full bg-amber-100 border border-amber-300 text-amber-800 hover:bg-amber-200 disabled:opacity-40 disabled:cursor-not-allowed rounded px-2 py-1 text-xs font-medium transition-colors"
            data-testid="oracle-snap-btn"
          >
            Snap to ε = {f.recommendedEpsilon.toFixed(2)}
          </button>
        </div>
      )}
      {f.verdict === "increase_epsilon" && f.recommendedEpsilon === null && (
        <p className="text-[11px] text-amber-800 leading-relaxed">
          No ε bin in the catalogue would bring SNR to {ORACLE_TARGET_SNR}.
          Consider narrowing the query (fewer group-by columns, tighter
          filters) instead of spending more ε.
        </p>
      )}
      {f.verdict === "over_budget" && (
        <p className="text-[11px] text-red-700 leading-relaxed">
          This query would cost more ε than remains on the ledger. Reduce
          ε, wait for a budget reset, or run it against a different dataset.
        </p>
      )}
      {f.verdict === "insufficient_data" && (
        <p className="text-[11px] text-gray-600 leading-relaxed">
          Simulation returned no numeric columns — the forecast is only
          available for aggregations whose outputs carry a noise scale.
        </p>
      )}
    </div>
  );
}
