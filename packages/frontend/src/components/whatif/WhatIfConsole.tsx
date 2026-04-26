/**
 * WhatIfConsole — §13.4 What-If Console drawer.
 *
 * Right-side slide-in showing a {Laplace, Gaussian} × {0.5, 1, 2, 5,
 * 10} grid of counterfactual simulations against a single baseline
 * query. Every cell is a free simulation (ε = 0 on the server), so the
 * drawer is safe to open even when the user's budget is tight.
 *
 * The drawer is a pure presenter — all ranking / summary / variant
 * construction lives in `lib/whatIf.ts`, all network in
 * `hooks/useWhatIfGrid.ts`. Click a cell → parent-supplied `onReopen`
 * fires with the variant draft so the Query Builder can rehydrate.
 *
 * Disabled states covered:
 *  - No draft in this session (audit-sourced row). Drawer shows a
 *    help line and the grid is hidden.
 *  - No baseline envelope. Drawer shows a pending state (we wait for
 *    the envelope to load so the baseline badge lands on the right cell).
 */
import { useEffect } from "react";
import type { QueryResultEnvelope } from "shared/types";
import type { QueryDraft } from "../../types/query-draft";
import { useWhatIfGrid } from "../../hooks/useWhatIfGrid";
import {
  WHATIF_EPSILONS,
  WHATIF_MECHANISMS,
  canWhatIf,
  variantKey,
  type WhatIfCell,
} from "../../lib/whatIf";

interface WhatIfConsoleProps {
  isOpen: boolean;
  onClose: () => void;
  /** Baseline draft — required to fan out simulations. */
  draft: QueryDraft | null;
  /** Baseline envelope — used for the "this is what you ran" badge. */
  envelope: QueryResultEnvelope | null;
  /**
   * Fired when the user clicks a grid cell. The parent routes to
   * `/dashboard` and primes the Query Builder with the variant.
   */
  onReopen?: (draft: QueryDraft) => void;
}

export function WhatIfConsole({
  isOpen,
  onClose,
  draft,
  envelope,
  onReopen,
}: WhatIfConsoleProps) {
  // Hook is always called — the `enabled` flag gates the network.
  const { cells, variantDraftByKey, summary, isLoading } = useWhatIfGrid(
    draft,
    envelope,
    isOpen && canWhatIf(draft)
  );

  // Escape dismiss. Bound only while open so it doesn't steal keys
  // from other drawers.
  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const available = canWhatIf(draft);

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-label="What-If Console"
      data-testid="whatif-drawer"
    >
      <button
        type="button"
        aria-label="Close What-If Console"
        onClick={onClose}
        className="absolute inset-0 bg-black/30 backdrop-blur-[1px]"
      />

      <div className="relative w-full max-w-[640px] h-full bg-white shadow-2xl flex flex-col">
        <header className="px-5 py-4 border-b border-gray-200 flex items-start justify-between gap-3 flex-shrink-0">
          <div>
            <h2 className="text-sm font-semibold text-gray-900">
              What-If Console
            </h2>
            <p className="text-[11px] text-gray-500 mt-0.5 leading-relaxed">
              Counterfactual ε × mechanism grid. Each cell is a free
              simulation — <strong>no budget spent</strong>. Click to
              reopen with that (ε, mechanism).
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="text-gray-400 hover:text-gray-700 text-lg leading-none w-7 h-7 flex items-center justify-center rounded hover:bg-gray-100"
            aria-label="Close"
          >
            ×
          </button>
        </header>

        <div className="overflow-y-auto flex-1 p-5">
          {!available && (
            <div className="rounded-md border border-amber-200 bg-amber-50 p-4 text-xs text-amber-800">
              <div className="font-semibold mb-1">
                SQL unavailable for this query
              </div>
              <p className="leading-relaxed">
                This history row was loaded from the audit log, and the
                original SQL wasn't captured in this session. Re-run the
                query from the Dashboard to enable the What-If grid, or
                reopen a row that was submitted in this session.
              </p>
            </div>
          )}

          {available && (
            <>
              <SummaryBanner
                headline={summary.headline}
                detail={summary.detail}
                loading={isLoading}
              />
              <Grid
                cells={cells}
                variantDraftByKey={variantDraftByKey}
                onReopen={(d) => {
                  onClose();
                  onReopen?.(d);
                }}
              />
              <Legend />
            </>
          )}
        </div>
      </div>
    </div>
  );
}

// ─── Summary banner ──────────────────────────────────────────────────────────

function SummaryBanner({
  headline,
  detail,
  loading,
}: {
  headline: string;
  detail: string;
  loading: boolean;
}) {
  return (
    <div
      className="rounded-md border border-indigo-200 bg-indigo-50 p-3 mb-4"
      data-testid="whatif-summary"
    >
      <div className="text-xs font-semibold text-indigo-900">{headline}</div>
      {detail && (
        <p className="text-[11px] text-indigo-800 leading-relaxed mt-1">
          {detail}
        </p>
      )}
      {loading && (
        <div className="text-[10px] text-indigo-700 mt-1">
          Simulating remaining cells…
        </div>
      )}
    </div>
  );
}

// ─── Grid ────────────────────────────────────────────────────────────────────

function Grid({
  cells,
  variantDraftByKey,
  onReopen,
}: {
  cells: WhatIfCell[];
  variantDraftByKey: Map<string, QueryDraft>;
  onReopen: (draft: QueryDraft) => void;
}) {
  // Two rows (mechanisms) × five columns (ε bins). Lay out explicitly
  // rather than letting flexbox reflow so the "this is where you are"
  // badge always lines up with its column header.
  return (
    <div
      className="rounded-md border border-gray-200 overflow-hidden"
      data-testid="whatif-grid"
    >
      <div
        className="grid gap-px bg-gray-200"
        style={{
          gridTemplateColumns: `100px repeat(${WHATIF_EPSILONS.length}, minmax(0, 1fr))`,
        }}
      >
        {/* Top-left corner */}
        <div className="bg-white px-3 py-2 text-[10px] uppercase tracking-wide text-gray-500 font-semibold">
          mechanism ↓ / ε →
        </div>
        {/* Column headers */}
        {WHATIF_EPSILONS.map((eps) => (
          <div
            key={eps}
            className="bg-white px-2 py-2 text-center text-[11px] font-mono text-gray-700"
          >
            ε = {eps}
          </div>
        ))}

        {WHATIF_MECHANISMS.map((mech) => (
          <Row
            key={mech}
            mechanism={mech}
            cells={cells.filter((c) => c.variant.mechanism === mech)}
            variantDraftByKey={variantDraftByKey}
            onReopen={onReopen}
          />
        ))}
      </div>
    </div>
  );
}

function Row({
  mechanism,
  cells,
  variantDraftByKey,
  onReopen,
}: {
  mechanism: string;
  cells: WhatIfCell[];
  variantDraftByKey: Map<string, QueryDraft>;
  onReopen: (draft: QueryDraft) => void;
}) {
  return (
    <>
      <div className="bg-white px-3 py-2 flex items-center text-[11px] font-mono text-gray-700 capitalize">
        {mechanism}
      </div>
      {cells.map((c) => (
        <Cell
          key={c.key}
          cell={c}
          draft={variantDraftByKey.get(c.key) ?? null}
          onReopen={onReopen}
        />
      ))}
    </>
  );
}

function Cell({
  cell,
  draft,
  onReopen,
}: {
  cell: WhatIfCell;
  draft: QueryDraft | null;
  onReopen: (draft: QueryDraft) => void;
}) {
  const base = "bg-white px-2 py-2 text-[10px] flex flex-col gap-0.5 transition-colors";
  const state =
    cell.status === "pending"
      ? "text-gray-400"
      : cell.status === "error"
      ? "bg-rose-50"
      : cell.metrics?.noiseDominated
      ? "bg-amber-50"
      : cell.isMostEfficient
      ? "bg-emerald-50"
      : "";

  const clickable = cell.status === "ready" && !!draft;
  const borderRing = cell.matchesBaseline
    ? "ring-2 ring-inset ring-indigo-400"
    : "";

  const body = (() => {
    if (cell.status === "pending") {
      return <span className="text-[10px]">simulating…</span>;
    }
    if (cell.status === "error") {
      return (
        <span className="text-[10px] text-rose-700" title={cell.errorMessage ?? ""}>
          error
        </span>
      );
    }
    const m = cell.metrics;
    if (!m) {
      return <span className="text-[10px] text-gray-400">no columns</span>;
    }
    return (
      <>
        <span className="font-mono text-gray-800">
          ±{m.ciHalfWidth95.toFixed(2)}
        </span>
        <span className="text-[9px] text-gray-500 font-mono">
          SNR {m.snr.toFixed(1)}
        </span>
        <div className="flex flex-wrap gap-1 mt-0.5">
          {cell.isMostEfficient && (
            <span
              className="text-[9px] bg-emerald-600 text-white rounded px-1 py-0.5 font-semibold"
              title="Pareto-optimal: best signal/ε in this grid"
            >
              🏆 best
            </span>
          )}
          {cell.matchesBaseline && (
            <span className="text-[9px] bg-indigo-600 text-white rounded px-1 py-0.5 font-semibold">
              ran
            </span>
          )}
          {m.noiseDominated && (
            <span
              className="text-[9px] bg-amber-500 text-white rounded px-1 py-0.5"
              title="Noise dominates the signal at this ε — result untrustworthy"
            >
              noise-dom
            </span>
          )}
        </div>
      </>
    );
  })();

  const className = `${base} ${state} ${borderRing} ${
    clickable ? "cursor-pointer hover:bg-indigo-50" : "cursor-default"
  }`;
  const testId = `whatif-cell-${cell.key}`;
  const title =
    cell.status === "error"
      ? cell.errorMessage ?? "Simulation failed"
      : cell.status === "ready" && draft
      ? `Reopen with ε=${cell.variant.epsilon}, ${cell.variant.mechanism}`
      : "";

  if (clickable && draft) {
    return (
      <button
        type="button"
        className={`${className} text-left`}
        onClick={() => onReopen(draft)}
        data-testid={testId}
        title={title}
      >
        {body}
      </button>
    );
  }

  return (
    <div className={className} data-testid={testId} title={title}>
      {body}
    </div>
  );
}

// ─── Legend ──────────────────────────────────────────────────────────────────

function Legend() {
  return (
    <div className="mt-4 text-[11px] text-gray-600 space-y-1" data-testid="whatif-legend">
      <div className="font-semibold text-gray-700 uppercase tracking-wide text-[10px]">
        Reading the grid
      </div>
      <ul className="list-disc pl-4 space-y-0.5 leading-relaxed">
        <li>
          <span className="font-mono">±N</span> is the 95% CI half-width on the
          shakiest column — the cell you'd be staring at on the Dashboard.
        </li>
        <li>
          <span className="bg-emerald-100 border border-emerald-300 rounded px-1">
            🏆 best
          </span>{" "}
          is the Pareto-optimal cell: highest <em>signal / ε</em> among cells
          whose signal isn't noise-dominated.
        </li>
        <li>
          <span className="bg-indigo-100 border border-indigo-300 rounded px-1">
            ran
          </span>{" "}
          marks the (ε, mechanism) you actually used.
        </li>
        <li>
          <span className="bg-amber-100 border border-amber-300 rounded px-1">
            noise-dom
          </span>{" "}
          means the noise exceeds the signal — don't publish that cell.
        </li>
      </ul>
    </div>
  );
}

// Re-export `variantKey` for tests and the drawer caller so they can
// build deterministic data-testid selectors without hand-stringifying
// the variant tuple.
export { variantKey };
