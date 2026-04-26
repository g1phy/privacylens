/**
 * QueryHistoryTable — displays audit log entries from GET /v1/audit.
 * Refreshes every 15 seconds and when called to refetch externally.
 * Clicking a row calls onSelect to show the detail panel.
 */
import { useQuery } from "@tanstack/react-query";
import { apiGet } from "../../lib/api";
import type { AuditEntry, AuditResponse } from "shared/types";

interface QueryHistoryTableProps {
  selectedId: string | null;
  onSelect: (entry: AuditEntry) => void;
}

function NoiseIcon({ flags }: { flags: AuditEntry["attack_flags"] }) {
  if (flags.length === 0) return null;
  const severity = flags.some((f) => f.severity === "critical")
    ? "text-red-600"
    : flags.some((f) => f.severity === "warning")
    ? "text-amber-500"
    : "text-blue-500";
  return (
    <span className={`font-bold text-xs ${severity}`} title={flags.map((f) => f.type).join(", ")}>
      ⚠
    </span>
  );
}

export function QueryHistoryTable({ selectedId, onSelect }: QueryHistoryTableProps) {
  const { data, isLoading, isError, refetch } = useQuery<AuditResponse>({
    queryKey: ["audit"],
    queryFn: () => apiGet<AuditResponse>("/v1/audit?limit=50"),
    refetchInterval: 15_000,
    staleTime: 5_000,
  });

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-32 text-gray-400 text-sm">
        Loading history…
      </div>
    );
  }

  if (isError) {
    return (
      <div className="flex flex-col items-center justify-center h-32 gap-2">
        <span className="text-red-500 text-sm">Failed to load history.</span>
        <button
          type="button"
          onClick={() => void refetch()}
          className="text-xs text-blue-600 hover:underline"
        >
          Retry
        </button>
      </div>
    );
  }

  const entries = data?.entries ?? [];

  if (entries.length === 0) {
    return (
      <div className="flex items-center justify-center h-32 text-gray-400 text-sm">
        No queries yet. Run a query from the Dashboard.
      </div>
    );
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="bg-gray-50 text-gray-500 sticky top-0">
          <tr>
            <th className="px-3 py-2 text-left font-medium w-36">Time</th>
            <th className="px-3 py-2 text-left font-medium">Dataset</th>
            <th className="px-3 py-2 text-left font-medium">Type</th>
            <th className="px-3 py-2 text-right font-medium">ε spent</th>
            <th className="px-3 py-2 text-center font-medium w-8">Flags</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((entry) => {
            const isSelected = entry.query_id === selectedId;
            const ts = new Date(entry.timestamp);
            const timeStr = ts.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
            return (
              <tr
                key={entry.event_id}
                onClick={() => onSelect(entry)}
                className={`border-t border-gray-100 cursor-pointer transition-colors ${
                  isSelected
                    ? "bg-blue-50 border-l-2 border-l-blue-500"
                    : "hover:bg-gray-50"
                }`}
              >
                <td className="px-3 py-2 text-gray-500 font-mono">{timeStr}</td>
                <td className="px-3 py-2 text-gray-700">{entry.dataset_id}</td>
                <td className="px-3 py-2 text-gray-600">
                  <span
                    className={`inline-block px-1.5 py-0.5 rounded text-xs ${
                      entry.event_type === "query_completed"
                        ? "bg-green-50 text-green-700"
                        : entry.event_type === "query_failed"
                        ? "bg-red-50 text-red-600"
                        : "bg-gray-100 text-gray-600"
                    }`}
                  >
                    {entry.event_type.replace("query_", "")}
                  </span>
                </td>
                <td className="px-3 py-2 text-right font-mono text-gray-700">
                  {entry.epsilon_spent.toFixed(4)}
                </td>
                <td className="px-3 py-2 text-center">
                  <NoiseIcon flags={entry.attack_flags} />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
