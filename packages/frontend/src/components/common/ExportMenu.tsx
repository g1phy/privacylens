/**
 * ExportMenu — §13.1 Reproducible Visualization Export + Reopen.
 *
 * A compact "⋯" menu anchored to any result panel. Offers:
 *   - Export PNG    → rasterised chart with captioned footer
 *   - Export JSON   → self-describing envelope + draft payload
 *   - Reopen        → restores the original draft into the Query
 *                     Builder (disabled, with tooltip, for rows
 *                     where the draft was never captured in this
 *                     session — see `canReopen` in lib/exportResult).
 *
 * The menu takes a `getSvg()` thunk so the parent owns the SVG ref
 * and this component never has to traverse the DOM itself. That keeps
 * the rasterisation path testable: the tests for `drawChartImage` can
 * pass a constructed `<svg>` element directly and don't need to mount
 * a whole chart.
 */
import { useEffect, useRef, useState } from "react";
import type { QueryResultEnvelope } from "shared/types";
import type { QueryDraft } from "../../types/query-draft";
import {
  exportEnvelopeJson,
  exportEnvelopePng,
} from "../../lib/exportResult";

interface ExportMenuProps {
  envelope: QueryResultEnvelope | null;
  /** Originating draft, or null when unavailable (audit-sourced row). */
  draft?: QueryDraft | null;
  /** Returns the SVG element to rasterise. Null if the chart isn't rendered. */
  getSvg?: () => SVGSVGElement | null;
  /**
   * Fired when the user clicks Reopen. The parent routes to
   * `/dashboard` and primes `useQueryStore.activeQuery`.
   * Omit to hide the Reopen option entirely.
   */
  onReopen?: (draft: QueryDraft) => void;
  /** Optional className for the trigger button wrapper. */
  className?: string;
  /** Test hook so tests don't have to wait on real timers / canvas. */
  onError?: (err: unknown) => void;
}

/**
 * The `⋯` glyph reads as "more" across design systems; we keep it a
 * native button to inherit focus styling.
 */
export function ExportMenu({
  envelope,
  draft = null,
  getSvg,
  onReopen,
  className,
  onError,
}: ExportMenuProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  // Dismiss on outside click / Escape. Standard menu hygiene.
  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const canReopen = !!draft && !!onReopen;
  const disabled = !envelope;

  const handlePng = async () => {
    setOpen(false);
    if (!envelope) return;
    const svg = getSvg?.() ?? null;
    if (!svg) {
      onError?.(new Error("No chart to export"));
      return;
    }
    try {
      await exportEnvelopePng(envelope, svg);
    } catch (e) {
      onError?.(e);
    }
  };

  const handleJson = () => {
    setOpen(false);
    if (!envelope) return;
    try {
      exportEnvelopeJson(envelope, draft);
    } catch (e) {
      onError?.(e);
    }
  };

  const handleReopen = () => {
    setOpen(false);
    if (draft && onReopen) onReopen(draft);
  };

  return (
    <div
      ref={rootRef}
      className={`relative inline-block ${className ?? ""}`}
      data-testid="export-menu-root"
    >
      <button
        type="button"
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="Export and reopen options"
        data-testid="export-menu-trigger"
        className={`text-xs border rounded px-2 py-0.5 transition-colors ${
          disabled
            ? "border-gray-200 text-gray-300 cursor-not-allowed"
            : "border-gray-300 text-gray-700 hover:border-indigo-400 hover:text-indigo-700"
        }`}
        title="Export / Reopen"
      >
        ⋯
      </button>

      {open && !disabled && (
        <div
          role="menu"
          data-testid="export-menu-panel"
          className="absolute right-0 z-20 mt-1 min-w-[180px] rounded-md border border-gray-200 bg-white shadow-md text-xs py-1"
        >
          <MenuItem
            onClick={handlePng}
            testId="export-png"
            label="Export PNG"
            hint="Chart + caption with query_id, ε, mechanism"
          />
          <MenuItem
            onClick={handleJson}
            testId="export-json"
            label="Export JSON"
            hint="Self-describing envelope + draft"
          />
          <div className="border-t border-gray-100 my-1" />
          <MenuItem
            onClick={handleReopen}
            testId="reopen"
            label="Reopen in Query Builder"
            hint={
              canReopen
                ? "Restores SQL, ε, mechanism, δ"
                : "Query SQL not in this session — reload or re-run."
            }
            disabled={!canReopen}
          />
        </div>
      )}
    </div>
  );
}

function MenuItem({
  label,
  hint,
  onClick,
  disabled,
  testId,
}: {
  label: string;
  hint?: string;
  onClick: () => void;
  disabled?: boolean;
  testId: string;
}) {
  return (
    <button
      type="button"
      role="menuitem"
      onClick={onClick}
      disabled={disabled}
      data-testid={`export-menu-${testId}`}
      title={hint}
      className={`w-full text-left px-3 py-1.5 flex flex-col leading-tight transition-colors ${
        disabled
          ? "text-gray-300 cursor-not-allowed"
          : "text-gray-700 hover:bg-indigo-50 hover:text-indigo-700"
      }`}
    >
      <span className="font-medium">{label}</span>
      {hint && <span className="text-[10px] text-gray-400">{hint}</span>}
    </button>
  );
}
