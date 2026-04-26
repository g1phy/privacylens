import { useState, useMemo, useRef } from "react";
import { Link, useLocation } from "react-router-dom";
import { useDatasets } from "../hooks/useDatasets";
import { useDatasetSchema } from "../hooks/useDatasetSchema";
import { useSubmitQuery } from "../hooks/useSubmitQuery";
import { useSimulateQuery } from "../hooks/useSimulateQuery";
import { useCohortPreview } from "../hooks/useCohortPreview";
import { useBudgetStore } from "../stores/budgetStore";
import { useDatasetStore } from "../stores/datasetStore";
import { useQueryStore } from "../stores/queryStore";
import { QueryBuilder } from "../components/query/QueryBuilder";
import { ThemeToggle } from "../components/common/ThemeToggle";
import { UserMenu } from "../components/common/UserMenu";
import { ExportMenu } from "../components/common/ExportMenu";
import { DPBarChart } from "../components/charts/DPBarChart";
import { DPHistogram } from "../components/charts/DPHistogram";
import { NoiseIndicator } from "../components/charts/NoiseIndicator";
import { SignificanceInspector } from "../components/charts/SignificanceInspector";
import { SimulationPreview } from "../components/charts/SimulationPreview";
import { NoiseSandboxPanel } from "../components/charts/NoiseSandboxPanel";
import { TrustRadar } from "../components/charts/TrustRadar";
import { ProvenanceDrawer } from "../components/provenance/ProvenanceDrawer";
import { WhatIfConsole } from "../components/whatif/WhatIfConsole";
import { canWhatIf } from "../lib/whatIf";
import type { QueryDraft } from "../types/query-draft";
import type { QueryResultEnvelope, FilterClause, CohortPreviewResponse } from "shared/types";
import { buildChartData, pickDefaultColumn } from "../lib/chartData";
import { apiGet } from "../lib/api";
import type { BudgetResponse } from "shared/types";
import { useEffect } from "react";

// ─── Nav ──────────────────────────────────────────────────────────────────────

function NavLink({ to, label }: { to: string; label: string }) {
  const { pathname } = useLocation();
  const active = pathname.startsWith(to);
  return (
    <Link
      to={to}
      className={`px-3 py-1.5 text-sm rounded transition-colors ${
        active
          ? "bg-blue-100 text-blue-700 font-medium"
          : "text-gray-600 hover:text-gray-900 hover:bg-gray-100"
      }`}
    >
      {label}
    </Link>
  );
}

function BudgetBadge() {
  const snapshot = useBudgetStore((s) => s.snapshot);
  const isExhausted = useBudgetStore((s) => s.isExhausted);

  if (!snapshot) return null;

  const { remaining, total } = snapshot.global;
  const pct = total > 0 ? (remaining / total) * 100 : 0;

  const color = isExhausted
    ? "text-red-600 bg-red-50 border-red-200"
    : pct < 10
    ? "text-red-600 bg-red-50 border-red-200"
    : pct < 20
    ? "text-amber-600 bg-amber-50 border-amber-200"
    : "text-gray-600 bg-gray-50 border-gray-200";

  return (
    <span className={`text-xs font-mono border rounded px-2 py-0.5 ${color}`}>
      {isExhausted ? "Budget Exhausted" : `${remaining.toFixed(3)}ε / ${total}ε`}
    </span>
  );
}

function AppLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-gray-50">
      <header className="bg-white border-b border-gray-200 px-6 py-3 flex items-center gap-6">
        <span className="font-semibold text-gray-900 text-sm tracking-tight">
          PrivacyLens
        </span>
        <nav className="flex gap-1">
          <NavLink to="/dashboard" label="Dashboard" />
          <NavLink to="/plan" label="Plan" />
          <NavLink to="/budget" label="Budget" />
          <NavLink to="/history" label="History" />
          <NavLink to="/reports" label="Reports" />
        </nav>
        <div className="flex-1" />
        <BudgetBadge />
        <ThemeToggle />
        <UserMenu />
      </header>
      <main className="max-w-screen-xl mx-auto px-6 py-6">{children}</main>
    </div>
  );
}

// ─── Chart result panel ───────────────────────────────────────────────────────

function ResultPanel({
  envelope,
  onOpenProvenance,
  onOpenWhatIf,
  onReopen,
}: {
  envelope: QueryResultEnvelope | null;
  onOpenProvenance: () => void;
  onOpenWhatIf: () => void;
  onReopen: (draft: QueryDraft) => void;
}) {
  const chartContainerRef = useRef<HTMLDivElement | null>(null);
  const history = useQueryStore((s) => s.history);
  const draftsById = useQueryStore((s) => s.draftsById);

  // Helper the ExportMenu calls when the user picks "Export PNG".
  // Pulls the first SVG out of the rendered chart container — all
  // charts (DPBarChart / DPHistogram) render a single top-level SVG,
  // so this is unambiguous without threading a ref through each
  // chart component.
  const getChartSvg = () =>
    chartContainerRef.current?.querySelector("svg") ?? null;

  // ── All hooks must be called unconditionally, above the early return.
  // When `envelope` flips from null → non-null, React would otherwise see
  // extra `useMemo` calls appear and throw "Rendered more hooks than
  // during the previous render."
  const column = envelope ? pickDefaultColumn(envelope) : null;
  const result = envelope?.result ?? null;

  const points = useMemo(() => {
    if (!envelope || !column || !result) return [];
    try {
      return buildChartData(envelope, column);
    } catch {
      return [];
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [envelope, column]);

  // Per-bar noise scales for the Noise Sandbox. Every bar in a chart
  // comes from the same column → same `noise_scale` — we key by label
  // so the sandbox can still gate sampling on suppression per row.
  const noiseScaleByLabel = useMemo(() => {
    if (!column || !result) return {} as Record<string, number>;
    const sigma = result.noise_metadata.columns[column]?.noise_scale ?? 0;
    const map: Record<string, number> = {};
    for (const p of points) {
      map[p.label] = p.suppressed ? 0 : sigma;
    }
    return map;
  }, [result, column, points]);

  if (!envelope) {
    return (
      <div className="bg-white rounded-lg border border-gray-200 shadow-sm p-8 text-center">
        <p className="text-gray-400 text-sm">Run a query to see results here.</p>
        <p className="text-gray-300 text-xs mt-1">
          Simulate first for a free preview.
        </p>
      </div>
    );
  }

  const { privacy_accounting, attack_flags, simulated, cached } = envelope;
  const draft = draftsById.get(envelope.query_id) ?? null;

  const uncertaintyType =
    (column && result?.noise_metadata.columns[column]?.uncertainty_type) ?? null;

  // Detect histogram aggregation from column name
  const isHistogram =
    column?.startsWith("count_") || column?.startsWith("bin_") || column === "count";

  return (
    <div className="bg-white rounded-lg border border-gray-200 shadow-sm">
      {/* Header */}
      <div className="flex items-center justify-between px-4 py-3 border-b border-gray-200">
        <div className="flex items-center gap-2">
          <span className="text-sm font-semibold text-gray-800">Result</span>
          {simulated && (
            <span className="text-xs bg-amber-100 text-amber-700 border border-amber-200 rounded px-1.5 py-0.5">
              SIMULATED
            </span>
          )}
          {cached && (
            <span className="text-xs bg-green-100 text-green-700 border border-green-200 rounded px-1.5 py-0.5">
              CACHED
            </span>
          )}
          {/* Trust Radar — §13.3. Shape-encodes result health so
              reviewers can skim a page of results and spot the
              shaky ones without reading numbers. */}
          <TrustRadar
            envelope={envelope}
            session={history}
            size={36}
          />
        </div>
        <div className="flex items-center gap-3">
          <span className="text-xs text-gray-500 font-mono">
            ε spent: {privacy_accounting.epsilon_spent.toFixed(4)}
          </span>
          <button
            type="button"
            onClick={onOpenProvenance}
            className="text-xs border border-gray-300 text-gray-700 hover:border-indigo-400 hover:text-indigo-700 rounded px-2 py-0.5 transition-colors"
            data-testid="open-provenance"
            title="Show full DP provenance for this result"
          >
            Provenance
          </button>
          {/* What-If Console — §13.4. Only available when we still have
              the originating draft client-side; greys out otherwise. */}
          <button
            type="button"
            onClick={onOpenWhatIf}
            disabled={!canWhatIf(draft)}
            className={`text-xs border rounded px-2 py-0.5 transition-colors ${
              canWhatIf(draft)
                ? "border-gray-300 text-gray-700 hover:border-indigo-400 hover:text-indigo-700"
                : "border-gray-200 text-gray-300 cursor-not-allowed"
            }`}
            data-testid="open-whatif"
            title={
              canWhatIf(draft)
                ? "Compare ε × mechanism counterfactuals — free, no budget spent"
                : "Re-run the query to enable What-If"
            }
          >
            What-if 🔁
          </button>
          {/* Export / Reopen menu — §13.1. */}
          <ExportMenu
            envelope={envelope}
            draft={draft}
            getSvg={getChartSvg}
            onReopen={onReopen}
          />
        </div>
      </div>

      {/* Attack flags */}
      {attack_flags.length > 0 && (
        <div className="mx-4 mt-3 rounded-md bg-amber-50 border border-amber-200 p-3 text-xs text-amber-800">
          {attack_flags.map((f, i) => (
            <div key={i}>
              ⚠ <strong>{f.type}</strong> — {f.description}
            </div>
          ))}
        </div>
      )}

      {/* Chart */}
      {points.length > 0 && column && (
        <div className="p-4">
          <div ref={chartContainerRef}>
            {isHistogram ? (
              <DPHistogram points={points} column={column} width={560} />
            ) : (
              <DPBarChart points={points} column={column} width={560} />
            )}
          </div>

          {/* Noise Sandbox — §13.2. Client-side posterior cloud.
              Never spends budget, never re-requests noise. */}
          <NoiseSandboxPanel
            points={points}
            noiseScaleByLabel={noiseScaleByLabel}
            mechanism={privacy_accounting.mechanism_used}
            uncertaintyType={uncertaintyType}
            width={560}
          />

          {/* Noise indicators for first few points */}
          <div className="flex flex-wrap gap-2 mt-2">
            {points.slice(0, 4).map((p) => (
              <NoiseIndicator key={p.label} point={p} />
            ))}
          </div>

          {/* Significance inspector — only for non-histogram bar charts. The
              histogram layout is a single distribution view, so pairwise
              "A vs B" significance isn't the right question. */}
          {!isHistogram && (
            <SignificanceInspector
              envelope={envelope}
              points={points}
              column={column}
            />
          )}
        </div>
      )}

      {/* Privacy accounting */}
      <div className="px-4 py-3 text-xs text-gray-600 space-y-1 border-t border-gray-100">
        <div className="grid grid-cols-3 gap-4">
          <span>
            Requested ε: <strong>{privacy_accounting.requested_epsilon}</strong>
          </span>
          <span>
            Effective ε: <strong>{privacy_accounting.effective_epsilon}</strong>
          </span>
          <span>
            Spent ε: <strong>{privacy_accounting.epsilon_spent}</strong>
          </span>
        </div>
        <div>
          Mechanism: <strong>{privacy_accounting.mechanism_used}</strong> ·
          Composition: <strong>{privacy_accounting.composition_method}</strong>
          {privacy_accounting.from_cache && (
            <span className="ml-2 text-green-600">· from cache</span>
          )}
        </div>
      </div>

      {/* Row count summary */}
      {result && (
        <div className="px-4 pb-3 text-xs text-gray-400">
          {result.total_rows} rows · {result.suppressed_row_count} suppressed
        </div>
      )}
    </div>
  );
}

// ─── Filter completeness ──────────────────────────────────────────────────────

/**
 * A FilterClause is "complete" when every field the backend's `_build_where_sql`
 * reads for that op is populated. The cohort-preview hook runs eagerly on every
 * change to `activeFilters`, so we must skip half-typed clauses to avoid a 422
 * from `POST /v1/queries/preview-cohort`:
 *
 *   - `in` with empty `values`         → backend ValueError ("requires 'values'")
 *   - `between` with null `min`/`max`  → backend ValueError ("requires 'min'…")
 *   - `eq`/`neq`/`<`/`<=`/`>`/`>=` with empty `value` on a numeric column →
 *     `float("")` raises inside `_fmt_value`
 *
 * `FilterPanel.addFilter` seeds new rows with `{ op: "eq", value: "" }`, so this
 * triggers the moment the user clicks "+ Add filter" before they can type.
 */
function isFilterComplete(f: FilterClause): boolean {
  switch (f.op) {
    case "in":
      return Array.isArray(f.values) && f.values.length > 0;
    case "between":
      return f.min != null && f.max != null && !Number.isNaN(f.min) && !Number.isNaN(f.max);
    default:
      return f.value != null && String(f.value).trim() !== "";
  }
}

// ─── Dashboard page ───────────────────────────────────────────────────────────

export function DashboardPage() {
  const [currentDraft, setCurrentDraft] = useState<QueryDraft | null>(null);
  const [latestResult, setLatestResult] = useState<QueryResultEnvelope | null>(null);
  const [simulateEnabled, setSimulateEnabled] = useState(false);
  const [simulationEnvelope, setSimulationEnvelope] = useState<QueryResultEnvelope | null>(null);
  const [activeFilters, setActiveFilters] = useState<FilterClause[]>([]);
  const [provenanceOpen, setProvenanceOpen] = useState(false);
  const [whatIfOpen, setWhatIfOpen] = useState(false);

  const selectedDatasetId = useDatasetStore((s) => s.selectedDatasetId);
  const selectDataset = useDatasetStore((s) => s.selectDataset);
  const activeSchema = useDatasetStore((s) => s.activeSchema);
  const budgetRemaining = useBudgetStore((s) =>
    s.snapshot ? s.snapshot.global.remaining : null
  );
  const applyServerSnapshot = useBudgetStore((s) => s.applyServerSnapshot);

  const { data: datasets = [], isLoading: datasetsLoading, error: datasetsError } = useDatasets();
  const { data: schema = null } = useDatasetSchema(selectedDatasetId);
  const submitQuery = useSubmitQuery();

  // Cohort preview request — gated on (a) a selected dataset and (b) at least
  // one *complete* filter clause. Incomplete clauses are dropped rather than
  // sent: the backend would 422 on them (see `isFilterComplete` above).
  const cohortRequest = useMemo(() => {
    if (!selectedDatasetId) return null;
    const completeFilters = activeFilters.filter(isFilterComplete);
    if (completeFilters.length === 0) return null;
    return {
      dataset_id: selectedDatasetId,
      filters: completeFilters,
      group_by: [],
    };
  }, [selectedDatasetId, activeFilters]);

  const { data: cohortPreviewData, isFetching: isCohortLoading } = useCohortPreview(
    cohortRequest,
    cohortRequest !== null
  );

  // Simulation
  const { data: simData, isFetching: isSimulating } = useSimulateQuery(
    currentDraft,
    simulateEnabled
  );

  // When simulation succeeds, show preview and reset flag
  useEffect(() => {
    if (simData) {
      setSimulationEnvelope(simData);
      setSimulateEnabled(false);
    }
  }, [simData]);

  // Fetch initial budget snapshot on mount
  useEffect(() => {
    apiGet<BudgetResponse>("/v1/budget")
      .then((res) => applyServerSnapshot(res.budget))
      .catch(() => {
        // Budget fetch failed — will be populated after first query
      });
  }, [applyServerSnapshot]);

  const latestHistoryResult = useQueryStore((s) =>
    s.history.length > 0 ? s.history[s.history.length - 1] : null
  );
  const reopenDraft = useQueryStore((s) => s.reopenDraft);
  const draftsByIdAll = useQueryStore((s) => s.draftsById);
  const latestDraft = latestResult
    ? draftsByIdAll.get(latestResult.query_id) ?? null
    : null;

  const handleReopen = (draft: QueryDraft) => {
    // Pump the draft through the store — QueryBuilder subscribes
    // to `restoreSeq` and re-hydrates its controlled state.
    reopenDraft(draft);
    // Clear any stale result panel so the user isn't looking at the
    // previous query's chart while they edit the reopened one. The
    // new result lands here via the `latestHistoryResult` sync-effect
    // as soon as they click "Run Query".
    setLatestResult(null);
    setSimulationEnvelope(null);
  };

  // Sync latest result from store to local state
  useEffect(() => {
    if (latestHistoryResult) {
      setLatestResult(latestHistoryResult);
    }
  }, [latestHistoryResult]);

  const handleDatasetChange = (id: string) => {
    selectDataset(id);
    setActiveFilters([]);
    setSimulationEnvelope(null);
  };

  const handleDraftChange = (draft: QueryDraft) => {
    setCurrentDraft(draft);
    // Dismiss stale simulation when draft changes
    setSimulationEnvelope(null);
    setSimulateEnabled(false);
  };

  const handleSubmit = async (draft: QueryDraft) => {
    setSimulationEnvelope(null);
    try {
      const result = await submitQuery.mutateAsync(draft);
      setLatestResult(result);
    } catch {
      // Error handled in hook (budget exhausted, etc.)
    }
  };

  const handleSimulate = (_draft: QueryDraft) => {
    setSimulateEnabled(true);
  };

  const handleConfirmSimulation = async () => {
    if (currentDraft) {
      await handleSubmit(currentDraft);
    }
  };

  const handleDismissSimulation = () => {
    setSimulationEnvelope(null);
    setSimulateEnabled(false);
  };

  if (datasetsLoading) {
    return (
      <AppLayout>
        <div className="flex items-center justify-center h-64">
          <div className="text-gray-400 text-sm">Loading datasets…</div>
        </div>
      </AppLayout>
    );
  }

  if (datasetsError) {
    return (
      <AppLayout>
        <div className="flex items-center justify-center h-64">
          <div className="text-red-500 text-sm">
            Failed to load datasets. Is the backend running?
          </div>
        </div>
      </AppLayout>
    );
  }

  const resolvedSchema = schema ?? activeSchema() ?? null;
  const cohortPreview: CohortPreviewResponse | null = cohortPreviewData ?? null;

  return (
    <AppLayout>
      <div className="grid grid-cols-[420px_1fr] gap-6 items-start">
        <QueryBuilder
          datasets={datasets}
          selectedDatasetId={selectedDatasetId}
          schema={resolvedSchema}
          budgetRemaining={budgetRemaining}
          onDatasetChange={handleDatasetChange}
          onDraftChange={handleDraftChange}
          onSubmit={handleSubmit}
          onSimulate={handleSimulate}
          isSubmitting={submitQuery.isPending || isSimulating}
          activeFilters={activeFilters}
          onFiltersChange={setActiveFilters}
          cohortPreview={cohortPreview}
          isCohortLoading={isCohortLoading}
          simulationEnvelope={simulationEnvelope}
          isSimulating={isSimulating}
        />

        <div className="space-y-4">
          {/* Simulation preview (shown above real result when active) */}
          {simulationEnvelope && currentDraft && (
            <SimulationPreview
              envelope={simulationEnvelope}
              epsilon={currentDraft.epsilon}
              isConfirming={submitQuery.isPending}
              onConfirm={handleConfirmSimulation}
              onDismiss={handleDismissSimulation}
            />
          )}

          {/* Real result (hidden when simulation is active) */}
          {!simulationEnvelope && (
            <ResultPanel
              envelope={latestResult}
              onOpenProvenance={() => setProvenanceOpen(true)}
              onOpenWhatIf={() => setWhatIfOpen(true)}
              onReopen={handleReopen}
            />
          )}
        </div>
      </div>

      {/* Full DP provenance for the latest result. Uses the envelope already
          in memory — no extra network call. */}
      <ProvenanceDrawer
        isOpen={provenanceOpen}
        onClose={() => setProvenanceOpen(false)}
        envelope={latestResult}
      />

      {/* What-If Console — §13.4. ε × mechanism counterfactual grid for
          the latest result. Uses the same draftsById entry as Reopen. */}
      <WhatIfConsole
        isOpen={whatIfOpen}
        onClose={() => setWhatIfOpen(false)}
        draft={latestDraft}
        envelope={latestResult}
        onReopen={(d) => {
          setWhatIfOpen(false);
          handleReopen(d);
        }}
      />
    </AppLayout>
  );
}
