/**
 * SessionBudgetPlanner — multi-card privacy budget planner.
 *
 * An analyst sometimes has an "experimental session" in mind: several
 * related queries whose combined ε spend must fit inside a cap. This
 * panel makes that explicit:
 *
 *   • each card is a lightweight draft (dataset + SQL + ε + mechanism)
 *   • a running ε burn-down bar shows cumulative spend vs cap
 *   • cards that push the plan over cap are marked in red
 *   • a deterministic "Rebalance" button shrinks every card's ε
 *     proportionally so the whole plan fits
 *   • "Commit plan" runs each card sequentially via useSubmitQuery,
 *     stopping on the first failure so the ledger stays consistent.
 *
 * All card state is local — nothing in stores or on the backend changes
 * until the user explicitly clicks Commit.
 */
import { useMemo, useState } from "react";
import { useSubmitQuery } from "../../hooks/useSubmitQuery";
import { useDatasets } from "../../hooks/useDatasets";
import { createDraft } from "../../lib/queryDraft";
import {
  cumulativeEpsilons,
  makeEmptyCard,
  planTotals,
  rebalancePlan,
  type PlanCard,
} from "../../lib/sessionPlanner";
import type { DraftMechanism } from "../../types/query-draft";

export interface SessionBudgetPlannerProps {
  /** Remaining global ε on the ledger. Drives the cap unless overridden. */
  remainingBudget: number | null;
  /** Optional explicit cap (defaults to `remainingBudget`). */
  budgetCap?: number;
  /** Initial dataset suggestion for new cards. */
  defaultDatasetId?: string | null;
}

function StatusBadge({ status }: { status: PlanCard["commitStatus"] }) {
  switch (status) {
    case "running":
      return (
        <span className="text-[10px] bg-blue-50 text-blue-700 border border-blue-200 rounded px-1.5 py-0.5">
          running
        </span>
      );
    case "succeeded":
      return (
        <span className="text-[10px] bg-emerald-50 text-emerald-700 border border-emerald-200 rounded px-1.5 py-0.5">
          done
        </span>
      );
    case "failed":
      return (
        <span className="text-[10px] bg-red-50 text-red-700 border border-red-200 rounded px-1.5 py-0.5">
          failed
        </span>
      );
    default:
      return null;
  }
}

const MECHANISMS: DraftMechanism[] = ["auto", "laplace", "gaussian"];

export function SessionBudgetPlanner({
  remainingBudget,
  budgetCap,
  defaultDatasetId,
}: SessionBudgetPlannerProps) {
  const cap = budgetCap ?? remainingBudget ?? 0;
  const { data: datasets = [] } = useDatasets();
  const submitQuery = useSubmitQuery();

  const [cards, setCards] = useState<PlanCard[]>(() => {
    const ds = defaultDatasetId ?? datasets[0]?.dataset_id ?? "";
    return [makeEmptyCard({ datasetId: ds, index: 0 })];
  });
  const [committing, setCommitting] = useState(false);

  const totals = useMemo(() => planTotals(cards, cap), [cards, cap]);
  const cum = useMemo(() => cumulativeEpsilons(cards), [cards]);

  // ── card mutators ─────────────────────────────────────────────────────────
  const updateCard = (id: string, changes: Partial<PlanCard>) =>
    setCards((prev) => prev.map((c) => (c.id === id ? { ...c, ...changes } : c)));

  const removeCard = (id: string) =>
    setCards((prev) => prev.filter((c) => c.id !== id));

  const addCard = () => {
    const last = cards[cards.length - 1];
    const ds = last?.datasetId ?? defaultDatasetId ?? datasets[0]?.dataset_id ?? "";
    setCards((prev) => [...prev, makeEmptyCard({ datasetId: ds, index: prev.length })]);
  };

  const handleRebalance = () => setCards((prev) => rebalancePlan(prev, cap));

  // ── commit ────────────────────────────────────────────────────────────────
  const handleCommit = async () => {
    if (committing) return;
    setCommitting(true);
    // Work on a local mutable copy so the UI updates one card at a time.
    let snapshot: PlanCard[] = cards.map((c) => ({
      ...c,
      commitStatus: "idle",
      commitError: undefined,
      committedQueryId: undefined,
    }));
    setCards(snapshot);

    for (let i = 0; i < snapshot.length; i++) {
      const card = snapshot[i];
      if (!card.sql.trim() || !card.datasetId) {
        snapshot = snapshot.map((c, j) =>
          j === i
            ? { ...c, commitStatus: "failed", commitError: "Incomplete card" }
            : c
        );
        setCards(snapshot);
        break;
      }
      snapshot = snapshot.map((c, j) =>
        j === i ? { ...c, commitStatus: "running" } : c
      );
      setCards(snapshot);

      try {
        const draft = createDraft({
          datasetId: card.datasetId,
          sql: card.sql,
          epsilon: card.epsilon,
          mechanism: card.mechanism,
          delta: card.delta,
          minGroupSize: card.minGroupSize,
        });
        const env = await submitQuery.mutateAsync(draft);
        snapshot = snapshot.map((c, j) =>
          j === i
            ? { ...c, commitStatus: "succeeded", committedQueryId: env.query_id }
            : c
        );
        setCards(snapshot);
      } catch (err) {
        const msg =
          err && typeof err === "object" && "message" in err
            ? String((err as { message: unknown }).message)
            : "Submit failed";
        snapshot = snapshot.map((c, j) =>
          j === i ? { ...c, commitStatus: "failed", commitError: msg } : c
        );
        setCards(snapshot);
        break; // halt on first failure — ledger consistency
      }
    }
    setCommitting(false);
  };

  const canCommit =
    !committing &&
    cards.length > 0 &&
    cards.every((c) => c.sql.trim().length > 0 && c.datasetId) &&
    totals.firstOverIndex === null;

  // ── render ────────────────────────────────────────────────────────────────
  const pctUsed = cap > 0 ? Math.min(1.2, totals.total / cap) : 0;

  return (
    <div
      className="bg-white rounded-lg border border-gray-200 shadow-sm p-4 space-y-4"
      data-testid="session-budget-planner"
    >
      <header className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-gray-800">
            Session Budget Planner
          </h2>
          <p className="text-xs text-gray-500 mt-0.5 leading-relaxed">
            Stage several queries, see the cumulative ε burn, and rebalance
            before committing.
          </p>
        </div>
        <div className="text-xs text-right">
          <div className="text-gray-500">Cap</div>
          <div className="font-mono font-semibold text-gray-800">
            {cap.toFixed(3)}ε
          </div>
        </div>
      </header>

      {/* Burn-down bar */}
      <div
        className="h-3 bg-gray-100 rounded-full overflow-hidden relative"
        aria-label="Cumulative epsilon usage"
        role="progressbar"
        aria-valuenow={totals.total}
        aria-valuemin={0}
        aria-valuemax={cap || 1}
      >
        <div
          className={`h-full transition-all ${
            totals.firstOverIndex !== null ? "bg-red-500" : "bg-indigo-500"
          }`}
          style={{ width: `${Math.min(100, pctUsed * 100)}%` }}
        />
        {totals.firstOverIndex !== null && (
          <div
            className="absolute top-0 bottom-0 border-l-2 border-red-700"
            style={{ left: "100%" }}
            title="Budget cap"
          />
        )}
      </div>
      <div className="flex items-center justify-between text-xs">
        <span className="text-gray-600">
          Plan total:{" "}
          <span
            className={`font-mono font-semibold ${
              totals.firstOverIndex !== null
                ? "text-red-700"
                : "text-gray-800"
            }`}
            data-testid="plan-total"
          >
            {totals.total.toFixed(3)}ε
          </span>
        </span>
        {totals.deficit > 0 && (
          <span className="text-red-700" data-testid="plan-deficit">
            Over by {totals.deficit.toFixed(3)}ε
          </span>
        )}
        {totals.deficit === 0 && cards.length > 0 && (
          <span className="text-emerald-700">Fits the cap.</span>
        )}
      </div>

      {/* Cards */}
      <ol className="space-y-2">
        {cards.map((card, i) => {
          const isOver =
            totals.firstOverIndex !== null && i >= totals.firstOverIndex;
          return (
            <li
              key={card.id}
              data-testid={`plan-card-${card.id}`}
              className={`border rounded-md p-3 space-y-2 ${
                isOver
                  ? "border-red-300 bg-red-50/50"
                  : "border-gray-200 bg-gray-50/40"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <input
                  className="text-xs font-medium text-gray-700 bg-transparent outline-none border-b border-transparent focus:border-gray-300 flex-1 min-w-0"
                  value={card.label}
                  onChange={(e) => updateCard(card.id, { label: e.target.value })}
                />
                <span
                  className="text-[10px] text-gray-500 font-mono"
                  data-testid={`plan-card-cum-${card.id}`}
                >
                  Σ {cum[i].toFixed(3)}ε
                </span>
                <StatusBadge status={card.commitStatus} />
                <button
                  type="button"
                  onClick={() => removeCard(card.id)}
                  className="text-gray-400 hover:text-red-600 text-xs"
                  aria-label={`Remove ${card.label}`}
                  disabled={committing}
                >
                  ✕
                </button>
              </div>

              <div className="grid grid-cols-3 gap-2 text-xs">
                <select
                  aria-label="Dataset"
                  className="border border-gray-300 rounded px-2 py-1 bg-white"
                  value={card.datasetId}
                  disabled={committing}
                  onChange={(e) =>
                    updateCard(card.id, { datasetId: e.target.value })
                  }
                >
                  <option value="" disabled>
                    Dataset…
                  </option>
                  {datasets.map((d) => (
                    <option key={d.dataset_id} value={d.dataset_id}>
                      {d.display_name}
                    </option>
                  ))}
                </select>
                <div className="flex items-center gap-1">
                  <span className="text-gray-500">ε</span>
                  <input
                    type="number"
                    min={0.05}
                    step={0.05}
                    value={card.epsilon}
                    disabled={committing}
                    onChange={(e) =>
                      updateCard(card.id, {
                        epsilon: Number(e.target.value) || 0,
                      })
                    }
                    className="flex-1 border border-gray-300 rounded px-2 py-1 font-mono"
                    data-testid={`plan-card-eps-${card.id}`}
                  />
                </div>
                <select
                  aria-label="Mechanism"
                  className="border border-gray-300 rounded px-2 py-1 bg-white"
                  value={card.mechanism}
                  disabled={committing}
                  onChange={(e) =>
                    updateCard(card.id, {
                      mechanism: e.target.value as DraftMechanism,
                    })
                  }
                >
                  {MECHANISMS.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              </div>

              <textarea
                aria-label={`SQL for ${card.label}`}
                placeholder="SELECT department, COUNT(*) FROM employees_demo GROUP BY department"
                className="w-full border border-gray-300 rounded px-2 py-1.5 font-mono text-[11px] bg-white"
                rows={2}
                value={card.sql}
                disabled={committing}
                onChange={(e) => updateCard(card.id, { sql: e.target.value })}
              />

              {card.commitError && (
                <p className="text-[11px] text-red-700 bg-red-50 border border-red-200 rounded px-2 py-1">
                  {card.commitError}
                </p>
              )}
              {card.committedQueryId && (
                <p className="text-[11px] text-emerald-700">
                  Query id:{" "}
                  <span className="font-mono">{card.committedQueryId}</span>
                </p>
              )}
            </li>
          );
        })}
      </ol>

      {/* Actions */}
      <div className="flex flex-wrap gap-2 pt-1 items-center">
        <button
          type="button"
          onClick={addCard}
          disabled={committing}
          className="px-3 py-1.5 text-xs border border-gray-300 rounded hover:border-gray-400 text-gray-700 disabled:opacity-40"
          data-testid="plan-add-card"
        >
          + Add step
        </button>
        <button
          type="button"
          onClick={handleRebalance}
          disabled={committing || totals.deficit === 0}
          className="px-3 py-1.5 text-xs border border-amber-300 bg-amber-50 text-amber-800 rounded hover:bg-amber-100 disabled:opacity-40"
          data-testid="plan-rebalance"
          title="Proportionally scale every card's ε so the total fits the cap."
        >
          Rebalance
        </button>
        <div className="flex-1" />
        <button
          type="button"
          onClick={handleCommit}
          disabled={!canCommit}
          className="px-4 py-1.5 text-xs font-medium bg-indigo-600 hover:bg-indigo-700 disabled:bg-gray-300 text-white rounded transition-colors"
          data-testid="plan-commit"
          title="Run every card sequentially. Halts on the first failure."
        >
          {committing ? "Committing…" : "Commit plan"}
        </button>
      </div>
    </div>
  );
}
