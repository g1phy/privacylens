import { useState, useCallback, useEffect, useRef } from "react";
import type { DatasetSchemaResponse, DatasetSummary, FilterClause } from "shared/types";
import type { DraftMechanism, QueryDraft } from "../../types/query-draft";
import {
  createDraft,
  updateDraft,
  buildSQL,
  DEFAULT_GAUSSIAN_DELTA,
  type AggType,
} from "../../lib/queryDraft";
import { useQueryStore } from "../../stores/queryStore";
import { EpsilonSlider } from "./EpsilonSlider";
import { EpsilonOracle } from "./EpsilonOracle";
import { SqlEditor } from "./SqlEditor";
import { FilterPanel } from "./FilterPanel";
import type { QueryResultEnvelope } from "shared/types";

interface QueryBuilderProps {
  datasets: DatasetSummary[];
  selectedDatasetId: string | null;
  schema: DatasetSchemaResponse | null;
  budgetRemaining: number | null;
  onDatasetChange: (id: string) => void;
  onDraftChange: (draft: QueryDraft) => void;
  onSubmit: (draft: QueryDraft) => void;
  onSimulate: (draft: QueryDraft) => void;
  isSubmitting: boolean;
  activeFilters: FilterClause[];
  onFiltersChange: (filters: FilterClause[]) => void;
  cohortPreview: import("shared/types").CohortPreviewResponse | null;
  isCohortLoading: boolean;
  /** Simulation envelope (free preview) powering the ε Oracle panel.
   * Null when no simulation has been requested or one is in flight. */
  simulationEnvelope?: QueryResultEnvelope | null;
  /** True while a simulate query is in flight — drives the Oracle's
   * "Simulating…" label. */
  isSimulating?: boolean;
}

type Mode = "visual" | "sql";

// Mirrors the backend's accepted bins in dp_engine/pipeline.py
// (`_EPSILON_BINS`). Bins ≤ 0.5 are excluded because backend reserves
// EPSILON_TEST=0.5 for the suppression threshold and rejects requests that
// snap to ≤ 0.5 with HTTP 400. See lib/queryDraft.ts for the canonical
// constant; this local copy is kept to avoid a cross-cut import.
const EPSILON_BINS = [1.0, 2.0, 5.0, 10.0] as const;

function getEffectiveEpsilon(epsilon: number): number {
  for (const b of EPSILON_BINS) {
    if (b >= epsilon) return b;
  }
  return EPSILON_BINS[EPSILON_BINS.length - 1];
}

const AGG_OPTIONS: { value: AggType; label: string }[] = [
  { value: "COUNT", label: "COUNT" },
  { value: "AVG", label: "AVG" },
  { value: "SUM", label: "SUM" },
  { value: "HISTOGRAM", label: "HISTOGRAM" },
];

// Mechanism picker — matches backend PrivacyOptions.mechanism literal.
// "exponential" is NOT offered: the pipeline chooses it for bounded
// summations internally; exposing it as a user toggle would be misleading.
const MECHANISM_OPTIONS: { value: DraftMechanism; label: string; hint: string }[] = [
  { value: "auto", label: "Auto", hint: "Backend picks (pure-DP default)" },
  { value: "laplace", label: "Laplace", hint: "Pure ε-DP, heavy-tailed noise" },
  { value: "gaussian", label: "Gaussian", hint: "(ε, δ)-DP, lighter tails" },
];

// Accepted δ range. Matches the documented Gaussian regime — δ ≥ 1e-9 is
// enforced by the backend; δ < 1/N is the textbook operational guidance.
const DELTA_MIN = 1e-9;
const DELTA_MAX = 1e-3;

export function QueryBuilder({
  datasets,
  selectedDatasetId,
  schema,
  budgetRemaining,
  onDatasetChange,
  onDraftChange,
  onSubmit,
  onSimulate,
  isSubmitting,
  activeFilters,
  onFiltersChange,
  cohortPreview,
  isCohortLoading,
  simulationEnvelope = null,
  isSimulating = false,
}: QueryBuilderProps) {
  const [mode, setMode] = useState<Mode>("visual");
  const [agg, setAgg] = useState<AggType>("COUNT");
  const [aggColumn, setAggColumn] = useState<string>("*");
  const [groupBy, setGroupBy] = useState<string[]>([]);
  const [epsilon, setEpsilon] = useState<number>(1.0);
  const [mechanism, setMechanism] = useState<DraftMechanism>("auto");
  const [delta, setDelta] = useState<number>(DEFAULT_GAUSSIAN_DELTA);
  const [minGroupSize, setMinGroupSize] = useState<number>(5);
  const [draft, setDraft] = useState<QueryDraft | null>(null);

  // §13.1 Reopen — watch the queryStore for restore signals. When
  // `restoreSeq` advances, pull the target draft and re-hydrate all
  // controlled state. We flip to `"sql"` mode because the exact SQL
  // is what survives the round-trip faithfully; recomputing visual
  // agg/groupBy from free-form SQL would be a guess.
  //
  // Two effects race on mount: this restore effect sets the draft, and
  // the sync-effect below would otherwise immediately overwrite it
  // with a freshly-derived visual-mode draft (both fire in the same
  // post-render tick; React's batching means the later `setDraft`
  // wins). The `skipNextSyncRef` flag tells the sync-effect to
  // no-op on the tick that follows a restore, so the restored SQL
  // actually survives.
  const restoredDraft = useQueryStore((s) => s.restoredDraft);
  const restoreSeq = useQueryStore((s) => s.restoreSeq);
  const lastAppliedSeqRef = useRef(0);
  const skipNextSyncRef = useRef(false);
  useEffect(() => {
    if (restoreSeq === lastAppliedSeqRef.current) return;
    if (!restoredDraft) return;
    lastAppliedSeqRef.current = restoreSeq;
    skipNextSyncRef.current = true;

    if (restoredDraft.dataset_id !== selectedDatasetId) {
      onDatasetChange(restoredDraft.dataset_id);
    }
    setMode("sql");
    setEpsilon(restoredDraft.epsilon);
    setMechanism(restoredDraft.mechanism);
    if (restoredDraft.mechanism === "gaussian" && restoredDraft.delta != null) {
      setDelta(restoredDraft.delta);
    }
    setMinGroupSize(restoredDraft.min_group_size);
    // Reset the internal draft so it carries the exact SQL the user
    // originally submitted; the sync-effect below will no-op once for it.
    setDraft(restoredDraft);
    onDraftChange(restoredDraft);
  }, [restoreSeq, restoredDraft, selectedDatasetId, onDatasetChange, onDraftChange]);

  // Numeric columns for aggregation
  const numericCols = schema?.columns.filter(
    (c) => !c.forbidden && (c.type === "numeric" || c.type === "integer")
  ) ?? [];

  // All non-forbidden columns for GROUP BY
  const groupableCols = schema?.columns.filter((c) => !c.forbidden) ?? [];

  // Build SQL from visual state (including WHERE from active filters)
  const buildVisualSQL = useCallback(() => {
    if (!selectedDatasetId || !schema) return "";
    const col = agg === "COUNT" ? "*" : aggColumn;
    let sql = buildSQL(agg, col, groupBy, schema.table_name);
    if (activeFilters.length > 0) {
      const clauses = activeFilters
        .filter((f) => f.column && f.op)
        .map((f) => {
          if (f.op === "between" && f.min != null && f.max != null)
            return `${f.column} BETWEEN ${f.min} AND ${f.max}`;
          if (f.op === "in" && f.values?.length)
            return `${f.column} IN (${f.values.map((v) => `'${v}'`).join(", ")})`;
          const val = typeof f.value === "string" ? `'${f.value}'` : String(f.value ?? "");
          const opMap: Record<string, string> = { eq: "=", neq: "!=", lt: "<", lte: "<=", gt: ">", gte: ">=" };
          return `${f.column} ${opMap[f.op] ?? "="} ${val}`;
        })
        .filter(Boolean);
      if (clauses.length > 0) {
        // Insert WHERE before GROUP BY (or at end)
        const gbIdx = sql.indexOf(" GROUP BY");
        const wherePart = ` WHERE ${clauses.join(" AND ")}`;
        sql = gbIdx >= 0
          ? sql.slice(0, gbIdx) + wherePart + sql.slice(gbIdx)
          : sql + wherePart;
      }
    }
    return sql;
  }, [agg, aggColumn, groupBy, selectedDatasetId, activeFilters]);

  // Derive sensitivity hints from schema
  const buildSensitivityHints = useCallback((): Record<string, { min: number; max: number }> => {
    if (!schema || agg === "COUNT" || agg === "HISTOGRAM") return {};
    const col = schema.columns.find((c) => c.name === aggColumn);
    if (!col || col.configured_min == null || col.configured_max == null) return {};
    return { [aggColumn]: { min: col.configured_min, max: col.configured_max } };
  }, [schema, agg, aggColumn]);

  // Sync draft when visual state changes
  useEffect(() => {
    if (!selectedDatasetId) return;
    // A restore just happened — it has already set `draft` to the
    // user-supplied envelope. Skip this tick so we don't overwrite it
    // with a draft derived from the initial visual-mode defaults.
    if (skipNextSyncRef.current) {
      skipNextSyncRef.current = false;
      return;
    }

    const sql = mode === "visual" ? buildVisualSQL() : (draft?.sql ?? "");
    const hints = buildSensitivityHints();

    const next =
      draft && draft.dataset_id === selectedDatasetId
        ? updateDraft(draft, {
            sql,
            epsilon,
            sensitivity_hints: hints,
            min_group_size: minGroupSize,
            mechanism,
            delta: mechanism === "gaussian" ? delta : undefined,
          })
        : createDraft({
            datasetId: selectedDatasetId,
            sql,
            epsilon,
            sensitivityHints: hints,
            minGroupSize,
            mechanism,
            delta: mechanism === "gaussian" ? delta : undefined,
          });

    setDraft(next);
    onDraftChange(next);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    agg,
    aggColumn,
    groupBy,
    epsilon,
    mechanism,
    delta,
    minGroupSize,
    selectedDatasetId,
    mode,
    activeFilters,
  ]);

  const handleSqlChange = (newSql: string) => {
    if (!selectedDatasetId) return;
    const next = draft
      ? updateDraft(draft, { sql: newSql })
      : createDraft({ datasetId: selectedDatasetId, sql: newSql, epsilon });
    setDraft(next);
    onDraftChange(next);
  };

  const handleGroupByToggle = (col: string) => {
    setGroupBy((prev) =>
      prev.includes(col) ? prev.filter((c) => c !== col) : [...prev, col]
    );
  };

  const handleSubmit = () => {
    if (draft?.isValid) onSubmit(draft);
  };

  const handleSimulate = () => {
    if (draft?.isValid) onSimulate(draft);
  };

  const effectiveEpsilon = getEffectiveEpsilon(epsilon);
  const exceedsBudget =
    budgetRemaining !== null && effectiveEpsilon > budgetRemaining;

  const displaySql = mode === "visual" ? buildVisualSQL() : (draft?.sql ?? "");

  return (
    <div className="bg-white rounded-lg border border-gray-200 shadow-sm">
      {/* Header */}
      <div className="flex items-center justify-between px-4 py-3 border-b border-gray-200">
        <h2 className="text-sm font-semibold text-gray-800">Query Builder</h2>
        <div className="flex gap-1 bg-gray-100 rounded p-0.5">
          {(["visual", "sql"] as Mode[]).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setMode(m)}
              className={`px-3 py-1 text-xs rounded transition-colors ${
                mode === m
                  ? "bg-white text-gray-900 shadow-sm font-medium"
                  : "text-gray-500 hover:text-gray-700"
              }`}
            >
              {m === "visual" ? "Visual" : "SQL"}
            </button>
          ))}
        </div>
      </div>

      <div className="p-4 space-y-4">
        {/* Dataset selector */}
        <div>
          <label className="block text-xs font-medium text-gray-600 mb-1">Dataset</label>
          <select
            className="w-full border border-gray-300 rounded-md px-3 py-1.5 text-sm bg-white focus:ring-2 focus:ring-blue-500 focus:border-blue-500 outline-none"
            value={selectedDatasetId ?? ""}
            onChange={(e) => onDatasetChange(e.target.value)}
          >
            <option value="" disabled>
              Select a dataset…
            </option>
            {datasets.map((d) => (
              <option key={d.dataset_id} value={d.dataset_id}>
                {d.display_name}
              </option>
            ))}
          </select>
        </div>

        {/* Visual mode controls */}
        {mode === "visual" && selectedDatasetId && (
          <>
            {/* Aggregation */}
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-gray-600 mb-1">
                  Aggregation
                </label>
                <select
                  className="w-full border border-gray-300 rounded-md px-3 py-1.5 text-sm bg-white focus:ring-2 focus:ring-blue-500 outline-none"
                  value={agg}
                  onChange={(e) => {
                    const next = e.target.value as AggType;
                    setAgg(next);
                    if (next === "COUNT") setAggColumn("*");
                    else if (next === "HISTOGRAM" && aggColumn === "*") {
                      // Default to first numeric column
                      setAggColumn(numericCols[0]?.name ?? "");
                    }
                  }}
                >
                  {AGG_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </div>

              {(agg !== "COUNT") && (
                <div>
                  <label className="block text-xs font-medium text-gray-600 mb-1">
                    Column
                  </label>
                  <select
                    className="w-full border border-gray-300 rounded-md px-3 py-1.5 text-sm bg-white focus:ring-2 focus:ring-blue-500 outline-none"
                    value={aggColumn}
                    onChange={(e) => setAggColumn(e.target.value)}
                  >
                    <option value="">Select column…</option>
                    {numericCols.map((c) => (
                      <option key={c.name} value={c.name}>
                        {c.name}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>

            {/* Group BY */}
            <div>
              <label className="block text-xs font-medium text-gray-600 mb-1">
                Group By
              </label>
              <div className="flex flex-wrap gap-2">
                {groupableCols.map((c) => (
                  <button
                    key={c.name}
                    type="button"
                    onClick={() => handleGroupByToggle(c.name)}
                    className={`px-2 py-0.5 text-xs rounded-full border transition-colors ${
                      groupBy.includes(c.name)
                        ? "bg-blue-100 border-blue-400 text-blue-700"
                        : "bg-white border-gray-300 text-gray-600 hover:border-gray-400"
                    }`}
                  >
                    {c.name}
                  </button>
                ))}
                {groupableCols.length === 0 && (
                  <span className="text-xs text-gray-400">No columns available</span>
                )}
              </div>
            </div>

            {/* Filters (WHERE) */}
            {schema && (
              <div className="border border-gray-200 rounded-md p-3 bg-gray-50">
                <FilterPanel
                  columns={schema.columns}
                  filters={activeFilters}
                  cohortPreview={cohortPreview}
                  isCohortLoading={isCohortLoading}
                  onFiltersChange={onFiltersChange}
                />
              </div>
            )}

            {/* SQL preview */}
            <div className="bg-gray-50 rounded-md p-3 font-mono text-xs text-gray-700 border border-gray-200 whitespace-pre-wrap">
              {displaySql || <span className="text-gray-400">Query will appear here</span>}
            </div>
          </>
        )}

        {/* SQL editor mode */}
        {mode === "sql" && (
          <SqlEditor
            value={displaySql}
            onChange={handleSqlChange}
          />
        )}

        {/* Privacy settings */}
        <div className="border-t border-gray-100 pt-4">
          <EpsilonSlider
            value={epsilon}
            onChange={setEpsilon}
            remainingBudget={budgetRemaining}
          />
          {/* ε Oracle — advisory forecast panel. Stays mounted so the
              empty-state "Simulate to forecast" button is always visible; a
              successful simulate lights it up with SNR + recommendation. */}
          <EpsilonOracle
            envelope={simulationEnvelope}
            epsilon={epsilon}
            isSimulating={isSimulating}
            canSimulate={draft?.isValid ?? false}
            onRequestSimulate={handleSimulate}
            onSnapEpsilon={setEpsilon}
          />
        </div>

        {/* Mechanism + δ — advanced DP configuration. Hidden behind a
            disclosure because 90% of analysts don't touch it; Laplace auto
            is the correct default for almost every aggregation. */}
        <details className="group" data-testid="mechanism-details">
          <summary className="cursor-pointer list-none flex items-center justify-between text-xs font-medium text-gray-600 hover:text-gray-800 select-none">
            <span className="flex items-center gap-2">
              <span className="text-gray-400 transition-transform group-open:rotate-90">▸</span>
              Mechanism <span className="text-gray-400">({mechanism})</span>
            </span>
            {mechanism === "gaussian" && (
              <span className="text-[10px] font-mono text-purple-700 bg-purple-50 border border-purple-200 rounded px-1.5 py-0.5">
                δ = {delta.toExponential(0)}
              </span>
            )}
          </summary>
          <div className="mt-3 space-y-3">
            <div className="grid grid-cols-3 gap-1.5" role="radiogroup" aria-label="Noise mechanism">
              {MECHANISM_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  role="radio"
                  aria-checked={mechanism === opt.value}
                  onClick={() => setMechanism(opt.value)}
                  title={opt.hint}
                  className={`px-2 py-1.5 text-xs rounded border transition-colors ${
                    mechanism === opt.value
                      ? "bg-blue-100 border-blue-400 text-blue-700 font-medium"
                      : "bg-white border-gray-300 text-gray-600 hover:border-gray-400"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            {mechanism === "gaussian" && (
              <div className="bg-purple-50/60 border border-purple-200 rounded-md p-3 space-y-2">
                <label className="block text-xs font-medium text-purple-900">
                  δ (failure probability)
                </label>
                <input
                  type="number"
                  step="any"
                  min={DELTA_MIN}
                  max={DELTA_MAX}
                  value={delta}
                  onChange={(e) => {
                    const v = Number(e.target.value);
                    if (Number.isFinite(v) && v > 0) setDelta(v);
                  }}
                  className="w-full border border-purple-300 rounded px-2 py-1 text-sm font-mono focus:ring-2 focus:ring-purple-500 outline-none"
                  data-testid="delta-input"
                />
                <p className="text-[11px] text-purple-800 leading-relaxed">
                  Gaussian uses (ε, δ)-DP. Keep δ ≪ 1/N —{" "}
                  <strong>{DEFAULT_GAUSSIAN_DELTA.toExponential(0)}</strong> is
                  a safe default for the demo dataset.
                </p>
              </div>
            )}

            {mechanism === "auto" && (
              <p className="text-[11px] text-gray-500 leading-relaxed">
                Backend selects the mechanism — currently Laplace for sum /
                count / average, exponential for bounded argmax. No δ.
              </p>
            )}

            {mechanism === "laplace" && (
              <p className="text-[11px] text-gray-500 leading-relaxed">
                Pure ε-DP. Heavier tails than Gaussian — larger 99% CI, but
                no δ parameter and simpler composition accounting.
              </p>
            )}
          </div>
        </details>

        <div className="flex items-center gap-3">
          <label className="text-xs font-medium text-gray-600">Min group size</label>
          <input
            type="number"
            min={1}
            max={100}
            value={minGroupSize}
            onChange={(e) => setMinGroupSize(Number(e.target.value))}
            className="w-20 border border-gray-300 rounded px-2 py-1 text-sm focus:ring-2 focus:ring-blue-500 outline-none"
          />
        </div>

        {/* Actions */}
        <div className="flex gap-2 pt-1">
          <button
            type="button"
            onClick={handleSimulate}
            disabled={!draft?.isValid || isSubmitting}
            className="px-3 py-2 text-sm font-medium border border-amber-400 text-amber-700 bg-amber-50 hover:bg-amber-100 disabled:opacity-40 disabled:cursor-not-allowed rounded-md transition-colors whitespace-nowrap"
            title="Preview results without spending budget"
          >
            Simulate (free)
          </button>
          <button
            type="button"
            onClick={handleSubmit}
            disabled={!draft?.isValid || isSubmitting || exceedsBudget}
            className="flex-1 bg-blue-600 hover:bg-blue-700 disabled:bg-gray-300 disabled:cursor-not-allowed text-white text-sm font-medium py-2 px-4 rounded-md transition-colors"
          >
            {isSubmitting ? (
              <span className="flex items-center justify-center gap-2">
                <span className="inline-block w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                Running…
              </span>
            ) : (
              `Run Query −${effectiveEpsilon.toFixed(2)}ε`
            )}
          </button>
        </div>
      </div>
    </div>
  );
}
