/**
 * BudgetDashboard — live privacy budget usage panel.
 *
 * Initial data: GET /v1/budget
 * Live updates: WebSocket budget_update events via wsHub
 *
 * Shows global budget bar + per-dataset breakdown.
 * Reflects consumed / remaining / reserved in real time.
 */
import { useEffect } from "react";
import { useBudgetStore } from "../../stores/budgetStore";
import { useAlertStore } from "../../stores/alertStore";
import { wsHub } from "../../lib/websocketHub";
import { apiGet } from "../../lib/api";
import type { BudgetResponse, BudgetUpdateEvent, BudgetScopeDetail } from "shared/types";

function BudgetBar({
  label,
  detail,
  total,
}: {
  label: string;
  detail: BudgetScopeDetail;
  total: number;
}) {
  const pctConsumed = total > 0 ? (detail.consumed / total) * 100 : 0;
  const pctReserved = total > 0 ? (detail.reserved / total) * 100 : 0;
  const pctRemaining = Math.max(0, 100 - pctConsumed - pctReserved);

  const barColor =
    pctRemaining < 10
      ? "bg-red-500"
      : pctRemaining < 25
      ? "bg-amber-400"
      : "bg-green-500";

  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between text-xs">
        <span className="font-medium text-gray-700">{label}</span>
        <span className="font-mono text-gray-500">
          {detail.remaining.toFixed(3)}ε remaining / {total}ε total
        </span>
      </div>
      {/* Stacked bar */}
      <div className="h-3 rounded-full bg-gray-100 overflow-hidden flex">
        <div
          className="h-full bg-gray-400 transition-all duration-500"
          style={{ width: `${pctConsumed}%` }}
          title={`Consumed: ${detail.consumed.toFixed(3)}ε`}
        />
        <div
          className="h-full bg-amber-300 transition-all duration-500"
          style={{ width: `${pctReserved}%` }}
          title={`Reserved: ${detail.reserved.toFixed(3)}ε`}
        />
        <div
          className={`h-full transition-all duration-500 ${barColor}`}
          style={{ width: `${pctRemaining}%` }}
          title={`Remaining: ${detail.remaining.toFixed(3)}ε`}
        />
      </div>
      <div className="flex gap-4 text-xs text-gray-400">
        <span className="flex items-center gap-1">
          <span className="inline-block w-2 h-2 rounded-sm bg-gray-400" />
          Consumed {detail.consumed.toFixed(3)}ε
        </span>
        {detail.reserved > 0.0001 && (
          <span className="flex items-center gap-1">
            <span className="inline-block w-2 h-2 rounded-sm bg-amber-300" />
            Reserved {detail.reserved.toFixed(3)}ε
          </span>
        )}
        <span className="flex items-center gap-1">
          <span className={`inline-block w-2 h-2 rounded-sm ${barColor}`} />
          Remaining {detail.remaining.toFixed(3)}ε
        </span>
      </div>
    </div>
  );
}

export function BudgetDashboard() {
  const snapshot = useBudgetStore((s) => s.snapshot);
  const isExhausted = useBudgetStore((s) => s.isExhausted);
  const applyServerSnapshot = useBudgetStore((s) => s.applyServerSnapshot);
  const budgetWarnings = useAlertStore((s) => s.budgetWarnings);
  const clearBudgetWarnings = useAlertStore((s) => s.clearBudgetWarnings);

  // Initial load
  useEffect(() => {
    apiGet<BudgetResponse>("/v1/budget")
      .then((res) => applyServerSnapshot(res.budget))
      .catch(() => {});
  }, [applyServerSnapshot]);

  // Live WS updates (supplementary to useWsConnection in App root)
  useEffect(() => {
    const unsub = wsHub.on("budget_update", (e) => {
      applyServerSnapshot((e as unknown as BudgetUpdateEvent).budget);
    });
    return unsub;
  }, [applyServerSnapshot]);

  if (!snapshot) {
    return (
      <div className="flex items-center justify-center h-32">
        <span className="text-gray-400 text-sm">Loading budget…</span>
      </div>
    );
  }

  const global = snapshot.global;

  return (
    <div className="space-y-6">
      {/* Exhausted banner */}
      {isExhausted && (
        <div className="rounded-md bg-red-50 border border-red-200 px-4 py-3 text-sm text-red-800 font-medium">
          Privacy budget exhausted — no further queries are allowed until reset.
        </div>
      )}

      {/* Budget warnings */}
      {budgetWarnings.length > 0 && (
        <div className="rounded-md bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-800">
          <div className="flex items-center justify-between mb-1">
            <span className="font-medium">Budget Warnings</span>
            <button
              type="button"
              onClick={clearBudgetWarnings}
              className="text-xs text-amber-600 hover:text-amber-800"
            >
              Dismiss all
            </button>
          </div>
          {budgetWarnings.map((w, i) => (
            <div key={i} className="text-xs mt-1">
              {w.scope === "global" ? "Global" : `Dataset ${w.dataset_id ?? ""}`}
              {" — "}
              {w.threshold_pct}% threshold reached ({w.remaining_epsilon.toFixed(3)}ε
              remaining)
            </div>
          ))}
        </div>
      )}

      {/* Global budget */}
      <div className="bg-white rounded-lg border border-gray-200 shadow-sm p-5">
        <h2 className="text-sm font-semibold text-gray-800 mb-4">
          Global Budget
          <span className="ml-2 text-xs font-normal text-gray-400">
            (all datasets combined)
          </span>
        </h2>
        <BudgetBar label="Global" detail={global} total={global.total} />
      </div>

      {/* Per-dataset budgets */}
      {snapshot.datasets.length > 0 && (
        <div className="bg-white rounded-lg border border-gray-200 shadow-sm p-5">
          <h2 className="text-sm font-semibold text-gray-800 mb-4">
            Per-Dataset Budget
          </h2>
          <div className="space-y-5">
            {snapshot.datasets.map((ds) => (
              <BudgetBar
                key={ds.dataset_id}
                label={ds.dataset_id}
                detail={ds}
                total={ds.total}
              />
            ))}
          </div>
        </div>
      )}

      {/* Composition info */}
      <div className="text-xs text-gray-400 px-1">
        Composition method: sequential · ε is consumed permanently per query
      </div>
    </div>
  );
}
