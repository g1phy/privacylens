/**
 * ProvenanceDrawer — full DP provenance for a single query result.
 *
 * Opens as a right-side slide-in over the dashboard. The drawer can either
 * render an envelope it already has (e.g. the latest dashboard result,
 * passed in via the `envelope` prop) OR pull it fresh from
 * `GET /v1/queries/{id}` when only a `queryId` is known (e.g. the History
 * page's "Open provenance" action).
 *
 * What it shows, grouped so the reviewer can audit trust signals at a
 * glance without digging through JSON:
 *   1. Privacy accounting   — requested / effective / spent ε, δ, mechanism, composition
 *   2. Noise — per column   — sensitivity, scale, SNR, 68/95/99 CI half-widths
 *   3. Suppression          — min_group_size, suppressed row count
 *   4. Attack flags         — full flag list with normalized predicate / cluster
 *   5. Cache / simulation   — simulated, cached, cache_expires_at
 *   6. Budget at time of run — remaining global budget snapshot
 *
 * None of these are re-computed client-side. Every number comes from the
 * envelope the backend signed off on. This is the "show your work" view.
 */
import { useEffect } from "react";
import type { QueryResultEnvelope } from "shared/types";
import { useQueryEnvelope } from "../../hooks/useQueryEnvelope";

interface ProvenanceDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  /**
   * Pre-fetched envelope to render. Skips the network call when present —
   * used on the Dashboard where the envelope is already in memory.
   */
  envelope?: QueryResultEnvelope | null;
  /**
   * query_id to fetch via `GET /v1/queries/{id}`. Ignored when `envelope`
   * is non-null. Used by the History page.
   */
  queryId?: string | null;
}

function Row({ label, value, mono }: { label: string; value: React.ReactNode; mono?: boolean }) {
  return (
    <div className="grid grid-cols-[140px_1fr] gap-2 text-xs items-baseline py-1">
      <span className="text-gray-500">{label}</span>
      <span className={mono ? "font-mono text-gray-800" : "text-gray-800"}>
        {value}
      </span>
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="border-b border-gray-100 px-5 py-4">
      <h3 className="text-xs font-semibold text-gray-700 uppercase tracking-wider mb-2">
        {title}
      </h3>
      {children}
    </section>
  );
}

export function ProvenanceDrawer({
  isOpen,
  onClose,
  envelope: presetEnvelope,
  queryId,
}: ProvenanceDrawerProps) {
  const shouldFetch = isOpen && !presetEnvelope && !!queryId;
  const { data: fetched, isLoading, error } = useQueryEnvelope(queryId ?? null, shouldFetch);
  const envelope = presetEnvelope ?? fetched ?? null;

  // Close on Escape — standard drawer UX. Bound only while open.
  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-label="Query provenance"
      data-testid="provenance-drawer"
    >
      {/* Scrim */}
      <button
        type="button"
        aria-label="Close provenance drawer"
        onClick={onClose}
        className="absolute inset-0 bg-black/30 backdrop-blur-[1px]"
      />

      {/* Panel */}
      <div className="relative w-full max-w-[520px] h-full bg-white shadow-2xl flex flex-col">
        <header className="px-5 py-4 border-b border-gray-200 flex items-center justify-between flex-shrink-0">
          <div>
            <h2 className="text-sm font-semibold text-gray-900">Query Provenance</h2>
            <p className="text-[11px] text-gray-500 mt-0.5">
              Every privacy signal the backend recorded for this run.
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

        <div className="overflow-y-auto flex-1">
          {isLoading && (
            <div className="p-8 text-sm text-gray-500">Loading envelope…</div>
          )}
          {error && (
            <div className="p-8 text-sm text-rose-600">
              Failed to load query envelope. It may have been purged from the
              audit log.
            </div>
          )}
          {envelope && <ProvenanceBody envelope={envelope} />}
        </div>
      </div>
    </div>
  );
}

function ProvenanceBody({ envelope }: { envelope: QueryResultEnvelope }) {
  const {
    query_id,
    status,
    simulated,
    cached,
    cache_expires_at,
    privacy_accounting: pa,
    result,
    attack_flags,
    query_metadata: meta,
    budget,
  } = envelope;

  return (
    <>
      <Section title="Identity">
        <Row label="Query ID" value={query_id} mono />
        <Row label="Status" value={status} />
        <Row
          label="Modality"
          value={
            <span className="flex flex-wrap gap-1">
              {simulated && (
                <span className="text-[10px] border rounded px-1.5 py-0.5 bg-amber-100 text-amber-800 border-amber-200 font-medium">
                  SIMULATED
                </span>
              )}
              {cached && (
                <span className="text-[10px] border rounded px-1.5 py-0.5 bg-emerald-100 text-emerald-800 border-emerald-200 font-medium">
                  CACHED
                </span>
              )}
              {!simulated && !cached && (
                <span className="text-[10px] border rounded px-1.5 py-0.5 bg-gray-100 text-gray-700 border-gray-200 font-medium">
                  LIVE
                </span>
              )}
            </span>
          }
        />
        {cache_expires_at && (
          <Row label="Cache expires" value={new Date(cache_expires_at).toLocaleString()} mono />
        )}
      </Section>

      <Section title="Privacy accounting">
        <Row label="Requested ε" value={pa.requested_epsilon.toFixed(4)} mono />
        <Row label="Effective ε (bin)" value={pa.effective_epsilon.toFixed(4)} mono />
        <Row label="Spent ε" value={pa.epsilon_spent.toFixed(4)} mono />
        {pa.epsilon_test_spent !== undefined && (
          <Row
            label="  ε for threshold"
            value={pa.epsilon_test_spent.toFixed(4)}
            mono
          />
        )}
        {pa.epsilon_query_spent !== undefined && (
          <Row
            label="  ε for query"
            value={pa.epsilon_query_spent.toFixed(4)}
            mono
          />
        )}
        <Row label="δ spent" value={pa.delta_spent.toExponential(2)} mono />
        <Row label="Mechanism" value={pa.mechanism_used} mono />
        <Row label="Composition" value={pa.composition_method} mono />
        <Row
          label="From cache"
          value={pa.from_cache ? "yes (no new ε drawn)" : "no"}
        />
      </Section>

      {result && (
        <Section title="Result shape">
          <Row label="Rows returned" value={result.total_rows} mono />
          <Row label="Rows suppressed" value={result.suppressed_row_count} mono />
          <Row label="Result mechanism" value={result.noise_metadata.mechanism} mono />
        </Section>
      )}

      {result && Object.keys(result.noise_metadata.columns).length > 0 && (
        <Section title="Per-column noise">
          <div className="space-y-3">
            {Object.entries(result.noise_metadata.columns).map(([col, m]) => (
              <div
                key={col}
                className="bg-gray-50 border border-gray-200 rounded-md p-3"
              >
                <div className="flex items-center justify-between mb-2">
                  <span className="font-mono text-xs font-medium text-gray-800">
                    {col}
                  </span>
                  <span className="text-[10px] uppercase tracking-wide border rounded px-1.5 py-0.5 bg-white text-gray-700 border-gray-200 font-mono">
                    {m.mechanism}
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[11px]">
                  <div>
                    <span className="text-gray-500">sensitivity</span>{" "}
                    <span className="font-mono text-gray-800">
                      {m.sensitivity.toFixed(3)}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">scale</span>{" "}
                    <span className="font-mono text-gray-800">
                      {m.noise_scale.toFixed(3)}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">SNR</span>{" "}
                    <span className="font-mono text-gray-800">
                      {m.signal_to_noise_ratio.toFixed(2)}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">noise dominates</span>{" "}
                    <span
                      className={`font-mono ${
                        m.noise_dominates ? "text-rose-600" : "text-emerald-600"
                      }`}
                    >
                      {m.noise_dominates ? "yes" : "no"}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">68% half-width</span>{" "}
                    <span className="font-mono text-gray-800">
                      ±{m.ci_half_width_68.toFixed(3)}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">95% half-width</span>{" "}
                    <span className="font-mono text-gray-800">
                      ±{m.ci_half_width_95.toFixed(3)}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">99% half-width</span>{" "}
                    <span className="font-mono text-gray-800">
                      ±{m.ci_half_width_99.toFixed(3)}
                    </span>
                  </div>
                  {m.uncertainty_type && (
                    <div>
                      <span className="text-gray-500">uncertainty</span>{" "}
                      <span className="font-mono text-gray-800">
                        {m.uncertainty_type}
                      </span>
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        </Section>
      )}

      {attack_flags.length > 0 && (
        <Section title={`Attack flags (${attack_flags.length})`}>
          <div className="space-y-2">
            {attack_flags.map((f, i) => (
              <div
                key={i}
                className={`rounded-md border p-3 text-xs ${
                  f.severity === "critical"
                    ? "bg-rose-50 border-rose-200"
                    : f.severity === "warning"
                    ? "bg-amber-50 border-amber-200"
                    : "bg-blue-50 border-blue-200"
                }`}
              >
                <div className="flex items-center gap-2 mb-1 flex-wrap">
                  <span className="font-semibold uppercase tracking-wide text-gray-800">
                    {f.type.replace(/_/g, " ")}
                  </span>
                  <span className="text-[10px] border rounded px-1.5 py-0.5 font-medium bg-white/70 text-gray-700 border-gray-200 font-mono">
                    {f.severity}
                  </span>
                  {f.cross_user && (
                    <span className="text-[10px] border rounded px-1.5 py-0.5 font-medium bg-purple-50 text-purple-700 border-purple-200">
                      cross-user
                    </span>
                  )}
                </div>
                <p className="text-gray-700 leading-relaxed">{f.description}</p>
                <p className="text-gray-500 mt-1">
                  mitigation: <span className="font-medium">{f.mitigation_applied}</span>
                </p>
                {f.normalized_predicate && (
                  <div className="mt-2">
                    <div className="text-gray-500 mb-0.5">Normalized predicate</div>
                    <div className="font-mono text-[10px] text-gray-700 break-all bg-white/60 rounded p-1.5 border border-gray-200">
                      {f.normalized_predicate}
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        </Section>
      )}

      <Section title="Execution">
        <Row label="Duration" value={`${meta.execution_time_ms.toFixed(1)} ms`} mono />
        <Row label="Rows scanned" value={meta.rows_scanned} mono />
        <Row
          label="Outliers excluded"
          value={meta.outlier_records_excluded}
          mono
        />
        <Row
          label="Query rewritten"
          value={meta.query_rewritten ? "yes" : "no"}
        />
        {Object.keys(meta.sensitivity_computed).length > 0 && (
          <div className="mt-2">
            <div className="text-gray-500 text-xs mb-1">Computed sensitivities</div>
            <div className="font-mono text-[11px] text-gray-700 bg-gray-50 rounded p-2 border border-gray-200">
              {Object.entries(meta.sensitivity_computed).map(([k, v]) => (
                <div key={k}>
                  {k}: {v}
                </div>
              ))}
            </div>
          </div>
        )}
      </Section>

      <Section title="Budget snapshot at run time">
        <Row
          label="Global remaining"
          value={`${budget.global.remaining.toFixed(3)} / ${budget.global.total}`}
          mono
        />
        <Row label="Global reserved" value={budget.global.reserved.toFixed(3)} mono />
        <Row label="Global consumed" value={budget.global.consumed.toFixed(3)} mono />
        <Row
          label="Exhausted"
          value={budget.budget_exhausted ? "yes" : "no"}
        />
      </Section>
    </>
  );
}
