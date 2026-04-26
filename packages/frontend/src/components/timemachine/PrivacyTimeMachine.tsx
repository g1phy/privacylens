/**
 * PrivacyTimeMachine — §13.6 Privacy Time Machine.
 *
 * A scrubber over the session's `useQueryStore.history` plus a side
 * panel showing the cumulative privacy state at the scrubbed step:
 *  - which query was just run,
 *  - cumulative ε spent vs total,
 *  - all attack flags accumulated up to this step,
 *  - controls for Branch (reopen the draft) and Export Replay.
 *
 * The scrubber is a native `<input type="range">` so keyboard
 * arrows, screen-reader labelling, and accessibility just work.
 *
 * State is local and ephemeral — nothing here mutates the budget,
 * spends ε, or talks to the network. All derivations run through
 * `lib/timeMachine.ts` which is pure & unit-tested.
 */
import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQueryStore } from "../../stores/queryStore";
import {
  buildReplayJson,
  canBranchAt,
  snapshotAt,
  timelineFromHistory,
} from "../../lib/timeMachine";
import { triggerDownload } from "../../lib/exportResult";

interface Props {
  /** When true, the bottom row's "Branch here" button routes to the
   *  Dashboard. The History page passes false because Branch already
   *  navigates away from this view. */
  closeOnBranch?: boolean;
}

export function PrivacyTimeMachine({ closeOnBranch = true }: Props) {
  const history = useQueryStore((s) => s.history);
  const draftsById = useQueryStore((s) => s.draftsById);
  const reopenDraft = useQueryStore((s) => s.reopenDraft);
  const navigate = useNavigate();

  const timeline = useMemo(() => timelineFromHistory(history), [history]);
  const lastIndex = timeline.ticks.length - 1;
  const [scrub, setScrub] = useState(lastIndex);

  // Whenever a new query is added, jump to the latest tick — feels
  // less surprising than staying parked on an old step.
  useEffect(() => {
    setScrub(lastIndex);
  }, [lastIndex]);

  if (timeline.ticks.length === 0) {
    return (
      <div
        className="rounded-lg border border-gray-200 bg-white p-8 text-center"
        data-testid="time-machine-empty"
      >
        <p className="text-sm text-gray-500">No history yet.</p>
        <p className="text-xs text-gray-400 mt-1">
          Run a query from the Dashboard — each query becomes a tick on
          the privacy trajectory.
        </p>
      </div>
    );
  }

  const snapshot = snapshotAt(timeline, scrub);
  const tick = snapshot.tick!;
  const ratio =
    timeline.budget_total > 0
      ? snapshot.cumulative_epsilon / timeline.budget_total
      : 0;

  const branchable = canBranchAt(snapshot, draftsById);

  const handleBranch = () => {
    if (!branchable || !snapshot.tick) return;
    const draft = draftsById.get(snapshot.tick.query_id);
    if (!draft) return;
    reopenDraft(draft);
    if (closeOnBranch) navigate("/dashboard");
  };

  const handleExport = () => {
    const payload = buildReplayJson(timeline);
    const blob = new Blob([JSON.stringify(payload, null, 2)], {
      type: "application/json",
    });
    const ymd = new Date().toISOString().slice(0, 10);
    triggerDownload(blob, `privacylens_replay_${ymd}.json`);
  };

  return (
    <div className="space-y-4" data-testid="time-machine-root">
      {/* Header with current step */}
      <div className="rounded-lg border border-gray-200 bg-white p-4">
        <div className="flex items-baseline justify-between mb-2">
          <h2 className="text-sm font-semibold text-gray-800">
            Privacy Time Machine
          </h2>
          <div className="text-xs text-gray-500 font-mono">
            step {scrub + 1} / {timeline.ticks.length}
          </div>
        </div>
        <p className="text-[11px] text-gray-500 leading-relaxed">
          Drag the scrubber (or use ←/→) to rewind the session. The
          panel below recomposes the privacy state at that step — what
          you knew, what you'd spent, and which attacks had fired.
          Nothing here mutates the ledger.
        </p>

        {/* Ticks ribbon */}
        <div className="mt-4">
          <div className="flex h-2 gap-px" aria-hidden="true">
            {timeline.ticks.map((t, i) => {
              const at = i === scrub;
              const passed = i <= scrub;
              const sevColor = (() => {
                if (t.worst_severity === "critical") return "bg-rose-500";
                if (t.worst_severity === "warning") return "bg-amber-500";
                if (t.worst_severity === "info") return "bg-blue-400";
                return passed ? "bg-emerald-400" : "bg-gray-200";
              })();
              return (
                <div
                  key={t.query_id + i}
                  className={`flex-1 rounded-sm ${sevColor} ${
                    at ? "ring-2 ring-indigo-500" : ""
                  }`}
                  title={`step ${i + 1}: ${t.query_id.slice(0, 8)}…${
                    t.cache_hit ? " (cache)" : ""
                  }${t.simulated ? " (simulated)" : ""}`}
                />
              );
            })}
          </div>
          <input
            type="range"
            min={0}
            max={lastIndex}
            value={scrub}
            onChange={(e) => setScrub(Number(e.target.value))}
            aria-label="Scrub session timeline"
            data-testid="time-machine-scrubber"
            className="w-full mt-2 accent-indigo-600"
          />
        </div>

        {/* Legend + actions */}
        <div className="mt-3 flex items-center justify-between gap-4">
          <div className="flex flex-wrap gap-3 text-[10px] text-gray-500">
            <LegendDot color="bg-emerald-400" label="clean" />
            <LegendDot color="bg-blue-400" label="info" />
            <LegendDot color="bg-amber-500" label="warning" />
            <LegendDot color="bg-rose-500" label="critical" />
            <LegendDot color="bg-gray-200" label="future" />
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={handleBranch}
              disabled={!branchable}
              className={`text-xs border rounded px-2.5 py-1 transition-colors ${
                branchable
                  ? "border-indigo-300 text-indigo-700 hover:bg-indigo-50"
                  : "border-gray-200 text-gray-300 cursor-not-allowed"
              }`}
              data-testid="time-machine-branch"
              title={
                branchable
                  ? "Reopen this query in the Query Builder — modify and re-run from this point"
                  : "Original SQL not in this session — branch unavailable"
              }
            >
              🌿 Branch here
            </button>
            <button
              type="button"
              onClick={handleExport}
              className="text-xs border border-gray-300 text-gray-700 hover:border-indigo-400 hover:text-indigo-700 rounded px-2.5 py-1 transition-colors"
              data-testid="time-machine-export"
              title="Download a self-describing replay JSON of the session"
            >
              Save replay
            </button>
          </div>
        </div>
      </div>

      {/* Snapshot panel */}
      <div
        className="grid grid-cols-1 md:grid-cols-3 gap-4"
        data-testid="time-machine-snapshot"
      >
        <SnapshotCard label="Active query">
          <div className="text-[11px] font-mono text-gray-700 break-all">
            {tick.query_id}
          </div>
          <div className="text-[10px] text-gray-500 mt-1 flex flex-wrap gap-1">
            {tick.simulated && (
              <span className="bg-amber-100 text-amber-800 border border-amber-200 rounded px-1">
                SIMULATED
              </span>
            )}
            {tick.cache_hit && (
              <span className="bg-emerald-100 text-emerald-800 border border-emerald-200 rounded px-1">
                CACHED
              </span>
            )}
            {!tick.simulated && !tick.cache_hit && (
              <span className="bg-gray-100 text-gray-600 border border-gray-200 rounded px-1">
                LIVE
              </span>
            )}
          </div>
          <div className="text-[10px] text-gray-500 mt-1">
            ε spent: {tick.epsilon_spent.toFixed(4)}
          </div>
        </SnapshotCard>

        <SnapshotCard label="Cumulative budget">
          <div className="text-xs font-mono text-gray-800">
            {snapshot.cumulative_epsilon.toFixed(3)} / {timeline.budget_total} ε
          </div>
          <div className="h-1.5 bg-gray-100 rounded mt-1 overflow-hidden">
            <div
              className={`h-full ${
                ratio > 0.9
                  ? "bg-rose-500"
                  : ratio > 0.6
                  ? "bg-amber-500"
                  : "bg-indigo-500"
              }`}
              style={{ width: `${Math.min(100, ratio * 100)}%` }}
            />
          </div>
          <div className="text-[10px] text-gray-500 mt-1">
            remaining: {snapshot.budget_remaining.toFixed(3)} ε
          </div>
        </SnapshotCard>

        <SnapshotCard
          label={`Attack flags so far (${snapshot.flags.length})`}
        >
          {snapshot.flags.length === 0 ? (
            <div className="text-[11px] text-gray-400">
              No detector flags up to this point.
            </div>
          ) : (
            <ul className="space-y-1 text-[11px] max-h-28 overflow-y-auto">
              {snapshot.flags.slice(0, 8).map((f, i) => (
                <li
                  key={i}
                  className={`rounded px-1.5 py-0.5 border ${
                    f.severity === "critical"
                      ? "bg-rose-50 border-rose-200 text-rose-700"
                      : f.severity === "warning"
                      ? "bg-amber-50 border-amber-200 text-amber-700"
                      : "bg-blue-50 border-blue-200 text-blue-700"
                  }`}
                >
                  <span className="font-mono uppercase">{f.type}</span> ·{" "}
                  <span className="text-gray-600">{f.severity}</span>
                </li>
              ))}
              {snapshot.flags.length > 8 && (
                <li className="text-gray-500 text-[10px]">
                  …and {snapshot.flags.length - 8} more
                </li>
              )}
            </ul>
          )}
        </SnapshotCard>
      </div>
    </div>
  );
}

function LegendDot({ color, label }: { color: string; label: string }) {
  return (
    <span className="flex items-center gap-1">
      <span className={`inline-block w-2 h-2 rounded-sm ${color}`} />
      {label}
    </span>
  );
}

function SnapshotCard({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="rounded-md border border-gray-200 bg-white p-3">
      <div className="text-[10px] uppercase tracking-wide text-gray-500 font-semibold mb-1.5">
        {label}
      </div>
      {children}
    </div>
  );
}
