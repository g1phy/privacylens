/**
 * FilterPanel — visual WHERE-clause builder.
 *
 * Lets the user add, edit, and remove filter clauses that are appended
 * to the query as a WHERE condition. Shows cohort preview results when
 * available (at-risk groups highlighted in amber).
 */

import { useState } from "react";
import type { FilterClause, CohortPreviewResponse, ColumnDefinition } from "shared/types";

interface FilterPanelProps {
  columns: ColumnDefinition[];
  filters: FilterClause[];
  cohortPreview: CohortPreviewResponse | null;
  isCohortLoading: boolean;
  onFiltersChange: (filters: FilterClause[]) => void;
}

const OPS: { value: FilterClause["op"]; label: string }[] = [
  { value: "eq", label: "=" },
  { value: "neq", label: "≠" },
  { value: "lt", label: "<" },
  { value: "lte", label: "≤" },
  { value: "gt", label: ">" },
  { value: "gte", label: "≥" },
  { value: "in", label: "in" },
  { value: "between", label: "between" },
];

function FilterRow({
  filter,
  columns,
  onUpdate,
  onRemove,
}: {
  filter: FilterClause;
  columns: ColumnDefinition[];
  onUpdate: (f: FilterClause) => void;
  onRemove: () => void;
}) {
  const col = columns.find((c) => c.name === filter.column);
  const isCategorical = col?.type === "categorical";
  const categories = col?.categories ?? [];

  return (
    <div className="flex items-center gap-2 text-sm">
      {/* Column */}
      <select
        className="border border-gray-300 rounded px-2 py-1 text-xs bg-white focus:ring-1 focus:ring-blue-500 outline-none"
        value={filter.column}
        onChange={(e) =>
          onUpdate({ ...filter, column: e.target.value, value: undefined, values: undefined, min: undefined, max: undefined })
        }
      >
        {columns.filter((c) => !c.forbidden).map((c) => (
          <option key={c.name} value={c.name}>
            {c.name}
          </option>
        ))}
      </select>

      {/* Operator */}
      <select
        className="border border-gray-300 rounded px-2 py-1 text-xs bg-white focus:ring-1 focus:ring-blue-500 outline-none"
        value={filter.op}
        onChange={(e) => onUpdate({ ...filter, op: e.target.value as FilterClause["op"] })}
      >
        {OPS.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>

      {/* Value */}
      {filter.op === "between" ? (
        <>
          <input
            type="number"
            placeholder="min"
            className="border border-gray-300 rounded px-2 py-1 text-xs w-20 focus:ring-1 focus:ring-blue-500 outline-none"
            value={filter.min ?? ""}
            onChange={(e) => onUpdate({ ...filter, min: Number(e.target.value) })}
          />
          <span className="text-gray-400 text-xs">–</span>
          <input
            type="number"
            placeholder="max"
            className="border border-gray-300 rounded px-2 py-1 text-xs w-20 focus:ring-1 focus:ring-blue-500 outline-none"
            value={filter.max ?? ""}
            onChange={(e) => onUpdate({ ...filter, max: Number(e.target.value) })}
          />
        </>
      ) : filter.op === "in" && isCategorical ? (
        <div className="flex flex-wrap gap-1">
          {categories.map((cat) => {
            const selected = (filter.values ?? []).includes(cat);
            return (
              <button
                key={cat}
                type="button"
                onClick={() => {
                  const prev = (filter.values ?? []) as string[];
                  const next = selected
                    ? prev.filter((v) => v !== cat)
                    : [...prev, cat];
                  onUpdate({ ...filter, values: next });
                }}
                className={`px-1.5 py-0.5 text-xs rounded border transition-colors ${
                  selected
                    ? "bg-blue-100 border-blue-400 text-blue-700"
                    : "bg-white border-gray-300 text-gray-600"
                }`}
              >
                {cat}
              </button>
            );
          })}
        </div>
      ) : isCategorical && categories.length > 0 ? (
        <select
          className="border border-gray-300 rounded px-2 py-1 text-xs bg-white focus:ring-1 focus:ring-blue-500 outline-none"
          value={String(filter.value ?? "")}
          onChange={(e) => onUpdate({ ...filter, value: e.target.value })}
        >
          <option value="">Select…</option>
          {categories.map((cat) => (
            <option key={cat} value={cat}>
              {cat}
            </option>
          ))}
        </select>
      ) : (
        <input
          type={col?.type === "numeric" || col?.type === "integer" ? "number" : "text"}
          placeholder="value"
          className="border border-gray-300 rounded px-2 py-1 text-xs w-28 focus:ring-1 focus:ring-blue-500 outline-none"
          value={filter.value != null ? String(filter.value) : ""}
          onChange={(e) => onUpdate({ ...filter, value: e.target.value })}
        />
      )}

      <button
        type="button"
        onClick={onRemove}
        className="text-gray-400 hover:text-red-500 text-xs px-1 transition-colors"
        title="Remove filter"
      >
        ×
      </button>
    </div>
  );
}

export function FilterPanel({
  columns,
  filters,
  cohortPreview,
  isCohortLoading,
  onFiltersChange,
}: FilterPanelProps) {
  const [_expanded, setExpanded] = useState(true);

  const addFilter = () => {
    const firstCol = columns.find((c) => !c.forbidden);
    if (!firstCol) return;
    onFiltersChange([...filters, { column: firstCol.name, op: "eq", value: "" }]);
    setExpanded(true);
  };

  const updateFilter = (index: number, f: FilterClause) => {
    const next = [...filters];
    next[index] = f;
    onFiltersChange(next);
  };

  const removeFilter = (index: number) => {
    onFiltersChange(filters.filter((_, i) => i !== index));
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <span className="text-xs font-medium text-gray-600">Filters (WHERE)</span>
        <button
          type="button"
          onClick={addFilter}
          className="text-xs text-blue-600 hover:text-blue-800 font-medium transition-colors"
        >
          + Add filter
        </button>
      </div>

      {filters.length === 0 ? (
        <p className="text-xs text-gray-400 italic">No filters — querying all rows.</p>
      ) : (
        <div className="space-y-2">
          {filters.map((f, i) => (
            <FilterRow
              key={i}
              filter={f}
              columns={columns}
              onUpdate={(updated) => updateFilter(i, updated)}
              onRemove={() => removeFilter(i)}
            />
          ))}
        </div>
      )}

      {/* Cohort preview results */}
      {(isCohortLoading || cohortPreview) && (
        <div className="mt-2 rounded-md bg-gray-50 border border-gray-200 p-2">
          {isCohortLoading ? (
            <span className="text-xs text-gray-400">Loading cohort preview…</span>
          ) : cohortPreview ? (
            <>
              <div className="text-xs text-gray-600 mb-1.5">
                ~{cohortPreview.approximate_total_rows.toLocaleString()} rows match
                {" · "}
                <span className="font-mono">ε {cohortPreview.epsilon_spent.toFixed(4)} spent</span>
              </div>
              {cohortPreview.groups.length > 0 && (
                <div className="space-y-0.5">
                  {cohortPreview.groups.map((g, i) => {
                    const groupLabel = Object.values(g.group_key).join(", ");
                    return (
                      <div
                        key={i}
                        className={`flex items-center justify-between text-xs px-2 py-1 rounded ${
                          g.at_risk_of_suppression
                            ? "bg-amber-50 text-amber-800 border border-amber-200"
                            : "text-gray-600"
                        }`}
                      >
                        <span className="font-medium">{groupLabel}</span>
                        <span className="font-mono">
                          ~{g.approximate_count.toLocaleString()}
                          {g.at_risk_of_suppression && (
                            <span className="ml-1 text-amber-600 font-semibold">⚠ low count</span>
                          )}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          ) : null}
        </div>
      )}
    </div>
  );
}
