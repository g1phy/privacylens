/**
 * QueryDetailPanel — detail view for a selected audit log entry.
 *
 * Shows:
 *  - Query ID, dataset, time, event type
 *  - Epsilon spent
 *  - Attack flags (highlighted with severity colour)
 *  - Query fingerprint
 *  - §13.3 Trust Radar glyph (fetched envelope) + §13.1 Export menu.
 *    Reopen is disabled for audit-sourced rows unless the draft is
 *    in `queryStore.draftsById` (i.e. the query ran in this session).
 *  - A compact DP chart rendered from the same envelope — so §13.1
 *    Export PNG has something to rasterise on this page as well.
 */
import { useMemo, useRef, useState } from "react";
import type { AuditEntry } from "shared/types";
import { useNavigate } from "react-router-dom";
import { useQueryEnvelope } from "../../hooks/useQueryEnvelope";
import { useQueryStore } from "../../stores/queryStore";
import { ExportMenu } from "../common/ExportMenu";
import { TrustRadar } from "../charts/TrustRadar";
import { DPBarChart } from "../charts/DPBarChart";
import { DPHistogram } from "../charts/DPHistogram";
import { WhatIfConsole } from "../whatif/WhatIfConsole";
import { canWhatIf } from "../../lib/whatIf";
import type { QueryDraft } from "../../types/query-draft";
import { buildChartData, pickDefaultColumn } from "../../lib/chartData";

interface QueryDetailPanelProps {
  entry: AuditEntry | null;
  /**
   * Fired when the user asks to see the full provenance envelope. The
   * History page owns the drawer state; the panel just emits the intent
   * so it doesn't need to know about routing / portals / etc.
   */
  onOpenProvenance?: (queryId: string) => void;
}

function SeverityBadge({ severity }: { severity: string }) {
  const color =
    severity === "critical"
      ? "bg-red-100 text-red-700 border-red-300"
      : severity === "warning"
      ? "bg-amber-100 text-amber-700 border-amber-300"
      : "bg-blue-50 text-blue-700 border-blue-200";
  return (
    <span className={`text-xs border rounded px-1.5 py-0.5 font-medium ${color}`}>
      {severity}
    </span>
  );
}

export function QueryDetailPanel({ entry, onOpenProvenance }: QueryDetailPanelProps) {
  const navigate = useNavigate();
  const reopenDraft = useQueryStore((s) => s.reopenDraft);
  const draftsById = useQueryStore((s) => s.draftsById);
  const sessionHistory = useQueryStore((s) => s.history);
  const { data: envelope } = useQueryEnvelope(entry?.query_id ?? null, !!entry);
  const [whatIfOpen, setWhatIfOpen] = useState(false);

  // Chart container ref for §13.1 PNG export. All hooks run
  // unconditionally so React's hook-order contract stays satisfied even
  // when `entry` is null and we short-circuit below.
  const chartContainerRef = useRef<HTMLDivElement | null>(null);
  const getChartSvg = () =>
    chartContainerRef.current?.querySelector("svg") ?? null;

  const column = envelope ? pickDefaultColumn(envelope) : null;
  const points = useMemo(() => {
    if (!envelope || !column) return [];
    try {
      return buildChartData(envelope, column);
    } catch {
      return [];
    }
  }, [envelope, column]);
  const isHistogram =
    !!column &&
    (column.startsWith("count_") || column.startsWith("bin_") || column === "count");

  if (!entry) {
    return (
      <div className="flex items-center justify-center h-full text-gray-400 text-sm p-8">
        Select a query from the table to see details.
      </div>
    );
  }

  const ts = new Date(entry.timestamp);
  const draft = draftsById.get(entry.query_id) ?? null;

  const handleReopen = (d: QueryDraft) => {
    reopenDraft(d);
    navigate("/dashboard");
  };

  return (
    <div className="p-4 space-y-4 text-sm">
      {/* Header */}
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="font-semibold text-gray-800 mb-1">Query Detail</h3>
          <div className="text-xs text-gray-500">
            {ts.toLocaleString()} · ID: <span className="font-mono">{entry.query_id}</span>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {envelope && (
            <TrustRadar
              envelope={envelope}
              session={sessionHistory}
              size={36}
            />
          )}
          <ExportMenu
            envelope={envelope ?? null}
            draft={draft}
            getSvg={getChartSvg}
            onReopen={handleReopen}
          />
          <button
            type="button"
            onClick={() => setWhatIfOpen(true)}
            disabled={!canWhatIf(draft)}
            className={`text-xs border rounded px-2 py-1 transition-colors whitespace-nowrap ${
              canWhatIf(draft)
                ? "border-gray-300 text-gray-700 hover:border-indigo-400 hover:text-indigo-700"
                : "border-gray-200 text-gray-300 cursor-not-allowed"
            }`}
            data-testid="open-whatif-history"
            title={
              canWhatIf(draft)
                ? "Compare ε × mechanism counterfactuals — free, no budget spent"
                : "SQL not in this session — re-run the query to enable What-If"
            }
          >
            What-if 🔁
          </button>
          {onOpenProvenance && (
            <button
              type="button"
              onClick={() => onOpenProvenance(entry.query_id)}
              className="text-xs border border-gray-300 text-gray-700 hover:border-indigo-400 hover:text-indigo-700 rounded px-2 py-1 transition-colors whitespace-nowrap"
              data-testid="open-provenance-history"
              title="Show full DP provenance envelope (mechanism, δ, sensitivities, cache status)"
            >
              Provenance →
            </button>
          )}
        </div>
      </div>

      <WhatIfConsole
        isOpen={whatIfOpen}
        onClose={() => setWhatIfOpen(false)}
        draft={draft}
        envelope={envelope ?? null}
        onReopen={handleReopen}
      />

      {/* Key metrics */}
      <div className="grid grid-cols-2 gap-3 text-xs">
        <div className="bg-gray-50 rounded-md p-3">
          <div className="text-gray-500 mb-0.5">Dataset</div>
          <div className="font-medium text-gray-800">{entry.dataset_id}</div>
        </div>
        <div className="bg-gray-50 rounded-md p-3">
          <div className="text-gray-500 mb-0.5">ε Spent</div>
          <div className="font-mono font-medium text-gray-800">
            {entry.epsilon_spent.toFixed(4)}
          </div>
        </div>
        <div className="bg-gray-50 rounded-md p-3">
          <div className="text-gray-500 mb-0.5">Event Type</div>
          <div className="font-medium text-gray-800">{entry.event_type}</div>
        </div>
        <div className="bg-gray-50 rounded-md p-3">
          <div className="text-gray-500 mb-0.5">Attack Flags</div>
          <div className="font-medium text-gray-800">{entry.attack_flags.length}</div>
        </div>
      </div>

      {/* Compact DP chart — driven by the fetched envelope. This is
          what §13.1 Export PNG rasterises on the history page. The
          detail-panel column is 380px wide (minus the 32px of outer
          `p-4` padding, so ~348px usable); 320px keeps the chart
          inside the block with some breathing room, and
          `overflow-x-auto` is defence-in-depth if the chart grows.
          Keeping the border/rounded on the wrapper without extra
          padding reclaims a few more pixels. */}
      {envelope && column && points.length > 0 && (
        <div className="rounded-md border border-gray-100 bg-white overflow-x-auto">
          <div ref={chartContainerRef}>
            {isHistogram ? (
              <DPHistogram points={points} column={column} width={320} height={220} />
            ) : (
              <DPBarChart points={points} column={column} width={320} height={220} />
            )}
          </div>
        </div>
      )}

      {/* Attack flags */}
      {entry.attack_flags.length > 0 && (
        <div className="space-y-2">
          <h4 className="text-xs font-semibold text-gray-700 uppercase tracking-wide">
            Attack Flags
          </h4>
          {entry.attack_flags.map((flag, i) => (
            <div
              key={i}
              className={`rounded-md border p-3 text-xs ${
                flag.severity === "critical"
                  ? "bg-red-50 border-red-200"
                  : flag.severity === "warning"
                  ? "bg-amber-50 border-amber-200"
                  : "bg-blue-50 border-blue-200"
              }`}
            >
              <div className="flex items-center gap-2 mb-1.5 flex-wrap">
                <span className="font-semibold text-gray-800 uppercase tracking-wide">
                  {flag.type.replace(/_/g, " ")}
                </span>
                <SeverityBadge severity={flag.severity} />
                {flag.cross_user && (
                  <span className="text-[10px] border rounded px-1.5 py-0.5 font-medium bg-purple-50 text-purple-700 border-purple-200">
                    cross-user
                  </span>
                )}
                {flag.reason_code && (
                  <span className="text-[10px] border rounded px-1.5 py-0.5 font-medium bg-gray-100 text-gray-600 border-gray-200">
                    {flag.reason_code.replace(/_/g, " ")}
                  </span>
                )}
              </div>
              <p className="text-gray-700 leading-relaxed">{flag.description}</p>
              {(flag.similarity_score != null || flag.cluster_size != null) && (
                <div className="mt-2 flex gap-3 text-gray-600">
                  {flag.similarity_score != null && (
                    <div>
                      similarity:{" "}
                      <span className="font-mono font-medium">
                        {flag.similarity_score.toFixed(2)}
                      </span>
                    </div>
                  )}
                  {flag.cluster_size != null && (
                    <div>
                      cluster size:{" "}
                      <span className="font-mono font-medium">{flag.cluster_size}</span>
                    </div>
                  )}
                </div>
              )}
              {flag.related_query_ids.length > 0 && (
                <div className="mt-2 text-gray-500">
                  Related queries:{" "}
                  {flag.related_query_ids.map((id) => (
                    <span key={id} className="font-mono">{id.slice(0, 8)}…</span>
                  ))}
                </div>
              )}
              {flag.related_user_ids && flag.related_user_ids.length > 0 && (
                <div className="mt-1 text-gray-500">
                  Related users:{" "}
                  {flag.related_user_ids.map((id) => (
                    <span key={id} className="font-mono mr-1">
                      {id.slice(0, 10)}
                      {id.length > 10 ? "…" : ""}
                    </span>
                  ))}
                </div>
              )}
              {flag.normalized_predicate && (
                <div className="mt-2">
                  <div className="text-gray-500 mb-0.5">Normalized predicate:</div>
                  <div className="font-mono text-[11px] text-gray-700 break-all bg-white/60 rounded p-1.5 border border-gray-200">
                    {flag.normalized_predicate}
                  </div>
                </div>
              )}
              <div className="mt-2 text-gray-500">
                Mitigation: <span className="font-medium">{flag.mitigation_applied}</span>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Fingerprint */}
      <div className="border-t border-gray-100 pt-3">
        <div className="text-xs text-gray-500 mb-1">Query Fingerprint</div>
        <div className="font-mono text-xs text-gray-600 break-all bg-gray-50 rounded p-2">
          {entry.query_fingerprint}
        </div>
      </div>
    </div>
  );
}
