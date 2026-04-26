/**
 * AttackSurfaceMap — visualises the "attack surface" of recent queries:
 * nodes are audit entries, edges are detector-confirmed relationships
 * (differencing pairs, averaging clusters, cross-user correlations).
 *
 * Data source: reuses the ["audit"] TanStack Query key — the exact same
 * cache that QueryHistoryTable populates. No extra HTTP.
 *
 * Interaction:
 *   - Click a node → side panel shows the entry's own flags.
 *   - Click an edge → side panel explains the relationship between the
 *     two endpoints, listing every flag that joined them.
 *
 * Layout is deterministic (radial, grouped by dataset) so re-renders don't
 * reshuffle the graph while the user is inspecting it.
 */
import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiGet } from "../../lib/api";
import {
  buildSurfaceGraph,
  layoutSurfaceGraph,
  datasetHue,
  severityColor,
  type SurfaceEdge,
  type SurfaceNode,
} from "../../lib/attackSurface";
import type { AuditResponse } from "shared/types";

const WIDTH = 640;
const HEIGHT = 440;

type Selection =
  | { kind: "node"; node: SurfaceNode }
  | { kind: "edge"; edge: SurfaceEdge }
  | null;

function ShortId({ id }: { id: string }) {
  return (
    <span className="font-mono text-[11px]">
      {id.length > 10 ? `${id.slice(0, 10)}…` : id}
    </span>
  );
}

function Legend({ datasets }: { datasets: string[] }) {
  return (
    <div className="flex flex-wrap gap-2 text-[11px]">
      {datasets.map((ds) => (
        <span
          key={ds}
          className="inline-flex items-center gap-1 border border-gray-200 rounded px-1.5 py-0.5 bg-white"
        >
          <span
            className="w-2 h-2 rounded-full"
            style={{ background: `hsl(${datasetHue(ds)}, 70%, 55%)` }}
          />
          <span className="text-gray-700">{ds}</span>
        </span>
      ))}
      <span className="inline-flex items-center gap-1 ml-2">
        <span className="w-4 h-0.5" style={{ background: severityColor("critical") }} />
        <span className="text-gray-500">critical</span>
      </span>
      <span className="inline-flex items-center gap-1">
        <span className="w-4 h-0.5" style={{ background: severityColor("warning") }} />
        <span className="text-gray-500">warning</span>
      </span>
      <span className="inline-flex items-center gap-1">
        <span className="w-4 h-0.5" style={{ background: severityColor("info") }} />
        <span className="text-gray-500">info</span>
      </span>
    </div>
  );
}

function Explainer({
  selection,
  nodesById,
}: {
  selection: Selection;
  nodesById: Map<string, SurfaceNode>;
}) {
  if (!selection) {
    return (
      <div className="text-xs text-gray-400 p-4 text-center">
        Click a node or a risky relation to see what linked it.
      </div>
    );
  }

  if (selection.kind === "node") {
    const n = selection.node;
    return (
      <div className="p-3 space-y-2 text-xs" data-testid="surface-node-detail">
        <h4 className="font-semibold text-gray-800">Query</h4>
        <div className="text-gray-500">
          <ShortId id={n.queryId} /> · {n.datasetId}
        </div>
        <div className="text-gray-500">
          {new Date(n.timestamp).toLocaleString()}
        </div>
        <div className="text-gray-700 font-mono">
          ε spent: {n.epsilonSpent.toFixed(4)}
        </div>
        {n.flags.length === 0 ? (
          <div className="text-emerald-700">No attack flags.</div>
        ) : (
          <ul className="space-y-1">
            {n.flags.map((f, i) => (
              <li
                key={i}
                className="border border-gray-200 rounded p-2 bg-gray-50"
              >
                <div className="flex items-center gap-2">
                  <span className="font-semibold uppercase tracking-wide text-gray-700">
                    {f.type}
                  </span>
                  <span
                    className="text-[10px] border rounded px-1 py-0.5"
                    style={{
                      color: severityColor(f.severity),
                      borderColor: severityColor(f.severity),
                    }}
                  >
                    {f.severity}
                  </span>
                </div>
                <p className="mt-1 text-gray-600">{f.description}</p>
              </li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  // edge
  const e = selection.edge;
  const a = nodesById.get(e.a);
  const b = nodesById.get(e.b);
  return (
    <div className="p-3 space-y-2 text-xs" data-testid="surface-edge-detail">
      <h4 className="font-semibold text-gray-800">Relationship</h4>
      <div className="text-gray-500">
        <ShortId id={e.a} /> ↔ <ShortId id={e.b} />
      </div>
      <div className="text-gray-600">
        Type(s):{" "}
        {e.types.map((t) => (
          <span
            key={t}
            className="inline-block mr-1 border rounded px-1.5 py-0.5 bg-white text-gray-700"
          >
            {t.replace(/_/g, " ")}
          </span>
        ))}
      </div>
      <div
        className="text-[11px] font-medium uppercase tracking-wide"
        style={{ color: severityColor(e.maxSeverity) }}
      >
        {e.maxSeverity}
      </div>
      {a && b && (
        <div className="grid grid-cols-2 gap-2 text-[11px] text-gray-500">
          <div className="bg-gray-50 border border-gray-200 rounded p-1.5">
            {a.datasetId} · ε={a.epsilonSpent.toFixed(3)}
          </div>
          <div className="bg-gray-50 border border-gray-200 rounded p-1.5">
            {b.datasetId} · ε={b.epsilonSpent.toFixed(3)}
          </div>
        </div>
      )}
      <ul className="space-y-1">
        {e.flags.map((f, i) => (
          <li
            key={i}
            className="border border-gray-200 rounded p-2 bg-gray-50"
          >
            <div className="font-semibold text-gray-700">{f.type}</div>
            <p className="text-gray-600">{f.description}</p>
            {f.normalized_predicate && (
              <div className="mt-1 font-mono text-[11px] text-gray-600 break-all">
                {f.normalized_predicate}
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function AttackSurfaceMap() {
  const { data, isLoading, isError, refetch } = useQuery<AuditResponse>({
    queryKey: ["audit"],
    queryFn: () => apiGet<AuditResponse>("/v1/audit?limit=50"),
    refetchInterval: 15_000,
    staleTime: 5_000,
  });

  const [selection, setSelection] = useState<Selection>(null);

  const { graph, positions, nodesById } = useMemo(() => {
    const entries = data?.entries ?? [];
    const graph = buildSurfaceGraph(entries);
    const positions = layoutSurfaceGraph(graph, { width: WIDTH, height: HEIGHT });
    const nodesById = new Map(graph.nodes.map((n) => [n.queryId, n]));
    return { graph, positions, nodesById };
  }, [data]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-64 text-gray-400 text-sm">
        Loading attack surface…
      </div>
    );
  }
  if (isError) {
    return (
      <div className="flex flex-col items-center justify-center h-64 gap-2">
        <span className="text-red-500 text-sm">Failed to load audit log.</span>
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
  if (graph.nodes.length === 0) {
    return (
      <div className="flex items-center justify-center h-64 text-gray-400 text-sm">
        No queries yet — run some from the Dashboard.
      </div>
    );
  }

  const nSelectedQueryIds = (() => {
    if (!selection) return new Set<string>();
    if (selection.kind === "node") return new Set([selection.node.queryId]);
    return new Set([selection.edge.a, selection.edge.b]);
  })();

  return (
    <div
      className="grid grid-cols-[1fr_280px] gap-4"
      data-testid="attack-surface-map"
    >
      <div className="space-y-2">
        <Legend datasets={graph.datasets} />
        <svg
          width={WIDTH}
          height={HEIGHT}
          className="bg-gray-50 rounded border border-gray-200"
          role="img"
          aria-label="Attack surface graph"
        >
          {/* Edges under nodes */}
          {graph.edges.map((edge) => {
            const pa = positions.get(edge.a);
            const pb = positions.get(edge.b);
            if (!pa || !pb) return null;
            const isSelected =
              selection?.kind === "edge" &&
              selection.edge.a === edge.a &&
              selection.edge.b === edge.b;
            return (
              <line
                key={`${edge.a}|${edge.b}`}
                x1={pa.x}
                y1={pa.y}
                x2={pb.x}
                y2={pb.y}
                stroke={severityColor(edge.maxSeverity)}
                strokeWidth={isSelected ? 3 : 1.5}
                strokeOpacity={isSelected ? 1 : 0.7}
                onClick={() => setSelection({ kind: "edge", edge })}
                className="cursor-pointer"
                data-testid={`surface-edge-${edge.a}-${edge.b}`}
              />
            );
          })}

          {/* Nodes on top */}
          {graph.nodes.map((node) => {
            const p = positions.get(node.queryId);
            if (!p) return null;
            const hue = datasetHue(node.datasetId);
            const strokeCol = severityColor(node.maxSeverity);
            const isFocused = nSelectedQueryIds.has(node.queryId);
            return (
              <g key={node.queryId}>
                <circle
                  cx={p.x}
                  cy={p.y}
                  r={p.r}
                  fill={`hsl(${hue}, 70%, 65%)`}
                  stroke={node.maxSeverity ? strokeCol : "#fff"}
                  strokeWidth={node.maxSeverity ? 2.5 : 1}
                  opacity={
                    selection && !isFocused && selection.kind === "edge"
                      ? 0.45
                      : 1
                  }
                  onClick={() => setSelection({ kind: "node", node })}
                  className="cursor-pointer"
                  data-testid={`surface-node-${node.queryId}`}
                >
                  <title>
                    {node.datasetId} · ε={node.epsilonSpent.toFixed(3)} ·{" "}
                    {node.flags.length} flag(s)
                  </title>
                </circle>
              </g>
            );
          })}
        </svg>
        <div className="text-[11px] text-gray-500">
          {graph.nodes.length} queries · {graph.edges.length} detected
          relationship{graph.edges.length === 1 ? "" : "s"}
        </div>
      </div>

      <div className="border border-gray-200 rounded bg-white min-h-[200px] relative">
        {selection && (
          <button
            type="button"
            onClick={() => setSelection(null)}
            className="absolute right-2 top-2 text-gray-400 hover:text-gray-600 text-xs"
            aria-label="Clear selection"
          >
            ✕
          </button>
        )}
        <Explainer selection={selection} nodesById={nodesById} />
      </div>
    </div>
  );
}
