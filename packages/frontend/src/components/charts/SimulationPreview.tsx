/**
 * SimulationPreview — shows a simulated result with SIMULATED badge,
 * CI chart, recommendation, and a "Confirm & Run" button.
 *
 * The user sees the noisy chart before spending real budget,
 * then confirms to run the actual query.
 */

import { useMemo } from "react";
import type { QueryResultEnvelope } from "shared/types";
import { buildChartData, pickDefaultColumn } from "../../lib/chartData";
import { DPBarChart } from "./DPBarChart";
import { NoiseIndicator } from "./NoiseIndicator";

// Mirrors backend `_EPSILON_BINS` minus the dead bins (≤ 0.5) the API
// rejects with HTTP 400 — see lib/queryDraft.ts for the rationale.
const EPSILON_BINS = [1.0, 2.0, 5.0, 10.0] as const;
function getEffectiveEpsilon(epsilon: number): number {
  for (const b of EPSILON_BINS) {
    if (b >= epsilon) return b;
  }
  return EPSILON_BINS[EPSILON_BINS.length - 1];
}

interface SimulationPreviewProps {
  envelope: QueryResultEnvelope;
  epsilon: number;
  isConfirming: boolean;
  onConfirm: () => void;
  onDismiss: () => void;
}

export function SimulationPreview({
  envelope,
  epsilon,
  isConfirming,
  onConfirm,
  onDismiss,
}: SimulationPreviewProps) {
  const column = pickDefaultColumn(envelope);

  const points = useMemo(() => {
    if (!column) return [];
    try {
      return buildChartData(envelope, column);
    } catch {
      return [];
    }
  }, [envelope, column]);

  const { simulation, privacy_accounting } = envelope;

  return (
    <div className="bg-white rounded-lg border border-amber-300 shadow-sm">
      {/* Header */}
      <div className="flex items-center justify-between px-4 py-3 border-b border-amber-200 bg-amber-50">
        <div className="flex items-center gap-2">
          <span className="text-xs font-bold bg-amber-400 text-white rounded px-2 py-0.5 tracking-wide">
            SIMULATED
          </span>
          <span className="text-sm font-medium text-amber-900">
            Preview — no budget spent
          </span>
        </div>
        <button
          type="button"
          onClick={onDismiss}
          className="text-amber-600 hover:text-amber-800 text-lg leading-none px-1 transition-colors"
          title="Dismiss simulation"
        >
          ×
        </button>
      </div>

      {/* Recommendation */}
      {simulation?.recommendation && (
        <div className="mx-4 mt-3 rounded-md bg-blue-50 border border-blue-200 px-3 py-2 text-xs text-blue-800">
          <strong>Recommendation:</strong> {simulation.recommendation.reason}
          {" · "}
          Suggested ε = <strong>{simulation.recommendation.suggested_epsilon}</strong>
          {" · "}
          Est. relative error ≈{" "}
          <strong>
            {(simulation.recommendation.estimated_relative_error_at_suggested * 100).toFixed(1)}%
          </strong>
        </div>
      )}

      {/* Chart */}
      {points.length > 0 && column && (
        <div className="p-4">
          <DPBarChart points={points} column={column} width={560} height={280} />

          {/* Per-column noise info */}
          <div className="flex flex-wrap gap-2 mt-2">
            {points.slice(0, 3).map((p) => (
              <NoiseIndicator key={p.label} point={p} />
            ))}
          </div>
        </div>
      )}

      {!column && (
        <div className="p-4 text-sm text-gray-400 text-center">
          No chartable columns in simulation result.
        </div>
      )}

      {/* Stats row */}
      <div className="px-4 py-2 text-xs text-gray-500 border-t border-gray-100 grid grid-cols-3 gap-3">
        <span>
          Effective ε:{" "}
          <strong className="text-gray-800">
            {privacy_accounting.effective_epsilon}
          </strong>
        </span>
        <span>
          Requested ε:{" "}
          <strong className="text-gray-800">{epsilon}</strong>
        </span>
        {simulation && (
          <span>
            Budget after:{" "}
            <strong className="text-gray-800">
              {simulation.budget_remaining_after_preview.toFixed(3)}ε
            </strong>
          </span>
        )}
      </div>

      {/* Actions */}
      <div className="flex items-center gap-3 px-4 py-3 border-t border-gray-200 bg-gray-50 rounded-b-lg">
        <button
          type="button"
          onClick={onConfirm}
          disabled={isConfirming}
          className="flex-1 bg-blue-600 hover:bg-blue-700 disabled:bg-gray-300 disabled:cursor-not-allowed text-white text-sm font-medium py-2 px-4 rounded-md transition-colors"
        >
          {isConfirming ? (
            <span className="flex items-center justify-center gap-2">
              <span className="inline-block w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" />
              Running…
            </span>
          ) : (
            `Confirm & Run −${getEffectiveEpsilon(epsilon).toFixed(2)}ε`
          )}
        </button>
        <button
          type="button"
          onClick={onDismiss}
          className="px-4 py-2 text-sm text-gray-600 hover:text-gray-800 border border-gray-300 rounded-md transition-colors"
        >
          Discard
        </button>
      </div>
    </div>
  );
}
