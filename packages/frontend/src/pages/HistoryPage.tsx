import { useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { QueryHistoryTable } from "../components/history/QueryHistoryTable";
import { QueryDetailPanel } from "../components/history/QueryDetailPanel";
import { AttackSurfaceMap } from "../components/history/AttackSurfaceMap";
import { ProvenanceDrawer } from "../components/provenance/ProvenanceDrawer";
import { PrivacyTimeMachine } from "../components/timemachine/PrivacyTimeMachine";
import { AttackReplayTab } from "../components/attack/AttackReplayTheater";
import { ThemeToggle } from "../components/common/ThemeToggle";
import { UserMenu } from "../components/common/UserMenu";
import type { AuditEntry } from "shared/types";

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

type HistoryTab = "audit" | "surface" | "timemachine" | "replay";

const TABS: { id: HistoryTab; label: string; hint: string }[] = [
  {
    id: "audit",
    label: "Audit Log",
    hint: "Chronological query list with detail panel.",
  },
  {
    id: "surface",
    label: "Attack Surface",
    hint:
      "Client-side graph of detector-confirmed relationships between recent queries.",
  },
  {
    id: "timemachine",
    label: "Time Machine",
    hint:
      "Scrub the session timeline — rewind ε, accumulated attack flags, and branch a new draft from any step.",
  },
  {
    id: "replay",
    label: "Attack Replay",
    hint:
      "Cinematic replay of detector-flagged queries, with mitigation explained step-by-step.",
  },
];

export function HistoryPage() {
  const [tab, setTab] = useState<HistoryTab>("audit");
  const [selected, setSelected] = useState<AuditEntry | null>(null);
  const [provenanceId, setProvenanceId] = useState<string | null>(null);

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
        <ThemeToggle />
        <UserMenu />
      </header>
      <main className="max-w-screen-lg mx-auto px-6 py-6">
        <div className="flex items-center justify-between mb-4">
          <h1 className="text-lg font-semibold text-gray-900">Query History</h1>
          <div
            className="flex gap-1 bg-gray-100 rounded p-0.5"
            role="tablist"
            aria-label="History view"
          >
            {TABS.map((t) => (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={tab === t.id}
                onClick={() => setTab(t.id)}
                title={t.hint}
                data-testid={`history-tab-${t.id}`}
                className={`px-3 py-1 text-xs rounded transition-colors ${
                  tab === t.id
                    ? "bg-white text-gray-900 shadow-sm font-medium"
                    : "text-gray-500 hover:text-gray-700"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>

        {tab === "audit" && (
          <div className="grid grid-cols-[1fr_380px] gap-6 items-start">
            {/* Table */}
            <div className="bg-white rounded-lg border border-gray-200 shadow-sm overflow-hidden">
              <div className="px-4 py-3 border-b border-gray-200">
                <span className="text-sm font-semibold text-gray-800">Audit Log</span>
                <span className="text-xs text-gray-400 ml-2">(newest first · auto-refresh 15s)</span>
              </div>
              <QueryHistoryTable
                selectedId={selected?.query_id ?? null}
                onSelect={setSelected}
              />
            </div>

            {/* Detail */}
            <div className="bg-white rounded-lg border border-gray-200 shadow-sm min-h-[200px]">
              <div className="px-4 py-3 border-b border-gray-200">
                <span className="text-sm font-semibold text-gray-800">Detail</span>
              </div>
              <QueryDetailPanel
                entry={selected}
                onOpenProvenance={(qid) => setProvenanceId(qid)}
              />
            </div>
          </div>
        )}

        {tab === "surface" && (
          <div className="bg-white rounded-lg border border-gray-200 shadow-sm p-4">
            <div className="mb-3">
              <h2 className="text-sm font-semibold text-gray-800">
                Attack Surface
              </h2>
              <p className="text-xs text-gray-500 mt-0.5 leading-relaxed">
                Each node is a recorded query; edges are detector-confirmed
                relationships (differencing pairs, averaging clusters,
                cross-user correlations). Click a node or edge to inspect.
              </p>
            </div>
            <AttackSurfaceMap />
          </div>
        )}

        {tab === "timemachine" && <PrivacyTimeMachine closeOnBranch={true} />}

        {tab === "replay" && <AttackReplayTab />}
      </main>

      <ProvenanceDrawer
        isOpen={!!provenanceId}
        onClose={() => setProvenanceId(null)}
        queryId={provenanceId}
      />
    </div>
  );
}
