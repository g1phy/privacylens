/**
 * AdminDatasetWizardPage — Phase B four-step dataset onboarding.
 *
 * Steps (driven by a discriminated-union reducer so invalid
 * transitions are unrepresentable in the type system):
 *   1. Upload      — pick a CSV or Parquet file, POST it to staging,
 *                    capture the `upload_id`.
 *   2. Infer       — POST `/uploads/{id}/infer`, render the column /
 *                    sample preview, let the admin proceed.
 *   3. Configure   — for every column, edit type / forbidden / bounds
 *                    / sensitivity / description; pre-filled from the
 *                    inference suggestions. Plus dataset-level fields
 *                    (id, display name, table name, ε budget,
 *                    min_group_size, allowed aggregations).
 *   4. Register    — POST `/v1/admin/datasets`. On success render the
 *                    receipt + a "Open in Query Builder" CTA. On
 *                    bounds_violation / schema_conflict, surface the
 *                    error inline with a "Force overwrite" toggle so
 *                    the admin can re-submit with `force=true`.
 *
 * State is NOT persisted to localStorage — staging files have a TTL
 * server-side and resuming a stale wizard against a missing upload_id
 * would 404 confusingly. If the admin navigates away mid-wizard, they
 * re-upload.
 */
import { useReducer, useState } from "react";
import type { FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation } from "@tanstack/react-query";
import type { ErrorResponse } from "shared/types";
import {
  inferDatasetSchema,
  registerDataset,
  uploadDataset,
  type ColumnSpec,
  type ColumnType,
  type InferredColumn,
  type InferResponse,
  type RegisterRequest,
  type RegisterResponse,
  type UploadResponse,
} from "../lib/adminApi";
import { ThemeToggle } from "../components/common/ThemeToggle";
import { UserMenu } from "../components/common/UserMenu";
import { AdminNav } from "../components/common/AdminNav";

const COLUMN_TYPES: ColumnType[] = ["numeric", "integer", "categorical", "text"];
const ALLOWED_AGGREGATIONS = [
  "count",
  "sum",
  "mean",
  "histogram",
  "median",
  "quantile",
];

function isErrorResponse(v: unknown): v is ErrorResponse {
  return (
    typeof v === "object" &&
    v !== null &&
    "error" in v &&
    "message" in v &&
    typeof (v as Record<string, unknown>).message === "string"
  );
}

// ─── Wizard state machine ───────────────────────────────────────────────────

type WizardState =
  | { step: "upload"; error: string | null }
  | {
      step: "infer";
      upload: UploadResponse;
      error: string | null;
    }
  | {
      step: "configure";
      upload: UploadResponse;
      inference: InferResponse;
      datasetForm: DatasetFormState;
      columnForm: ColumnFormState[];
      error: string | null;
    }
  | {
      step: "registered";
      receipt: RegisterResponse;
    };

type WizardAction =
  | { type: "uploaded"; upload: UploadResponse }
  | { type: "inference_done"; inference: InferResponse }
  | { type: "back_to_upload" }
  | { type: "back_to_infer" }
  | { type: "set_dataset_form"; patch: Partial<DatasetFormState> }
  | { type: "set_column_form"; index: number; patch: Partial<ColumnFormState> }
  | { type: "registered"; receipt: RegisterResponse }
  | { type: "set_error"; error: string | null };

interface DatasetFormState {
  dataset_id: string;
  display_name: string;
  description: string;
  table_name: string;
  epsilon_budget_total: number;
  min_group_size: number;
  allowed_aggregations: string[];
}

interface ColumnFormState {
  name: string;
  type: ColumnType;
  configured_min: string; // form input — coerced on submit
  configured_max: string;
  default_sensitivity: string;
  forbidden: boolean;
  description: string;
  categories: string[] | null;
}

function buildInitialDatasetForm(_inference: InferResponse): DatasetFormState {
  // The inference response is plumbed in for forward compatibility
  // (e.g. seeding `display_name` from a column heuristic later) — the
  // initial form is intentionally empty so the admin makes a
  // deliberate choice on the dataset id and table name.
  return {
    dataset_id: "",
    display_name: "",
    description: "",
    table_name: "",
    epsilon_budget_total: 10,
    min_group_size: 5,
    allowed_aggregations: ["count", "sum", "mean", "histogram"],
  };
}

function buildInitialColumnForms(inference: InferResponse): ColumnFormState[] {
  return inference.columns.map((c) => ({
    name: c.name,
    type: c.inferred_type,
    configured_min: c.suggested_min !== null ? String(c.suggested_min) : "",
    configured_max: c.suggested_max !== null ? String(c.suggested_max) : "",
    default_sensitivity:
      c.suggested_min !== null && c.suggested_max !== null
        ? String(c.suggested_max - c.suggested_min)
        : "",
    forbidden: false,
    description: "",
    categories: c.distinct_values,
  }));
}

function reducer(state: WizardState, action: WizardAction): WizardState {
  switch (action.type) {
    case "uploaded":
      return { step: "infer", upload: action.upload, error: null };
    case "inference_done": {
      if (state.step !== "infer") return state;
      return {
        step: "configure",
        upload: state.upload,
        inference: action.inference,
        datasetForm: buildInitialDatasetForm(action.inference),
        columnForm: buildInitialColumnForms(action.inference),
        error: null,
      };
    }
    case "back_to_upload":
      return { step: "upload", error: null };
    case "back_to_infer":
      if (state.step === "configure") {
        return { step: "infer", upload: state.upload, error: null };
      }
      return state;
    case "set_dataset_form":
      if (state.step !== "configure") return state;
      return {
        ...state,
        datasetForm: { ...state.datasetForm, ...action.patch },
      };
    case "set_column_form":
      if (state.step !== "configure") return state;
      return {
        ...state,
        columnForm: state.columnForm.map((c, i) =>
          i === action.index ? { ...c, ...action.patch } : c,
        ),
      };
    case "registered":
      return { step: "registered", receipt: action.receipt };
    case "set_error":
      if ("error" in state) {
        return { ...state, error: action.error } as WizardState;
      }
      return state;
  }
}

// ─── Step 1: Upload ─────────────────────────────────────────────────────────

function UploadStep({
  onUploaded,
  error,
}: {
  onUploaded: (u: UploadResponse) => void;
  error: string | null;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [progress, setProgress] = useState(0);

  const mutation = useMutation<UploadResponse, ErrorResponse, File>({
    mutationFn: (f) => uploadDataset(f, setProgress),
    onSuccess: onUploaded,
  });

  const message = mutation.error
    ? isErrorResponse(mutation.error)
      ? mutation.error.message
      : "Upload failed."
    : error;

  function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!file) return;
    setProgress(0);
    mutation.mutate(file);
  }

  return (
    <form
      onSubmit={onSubmit}
      data-testid="wizard-upload-step"
      className="rounded-lg border border-gray-200 bg-white p-5 shadow-sm space-y-4"
    >
      <h2 className="text-sm font-semibold text-gray-900">
        Step 1 of 4 — Upload
      </h2>
      <p className="text-xs text-gray-500">
        Pick a CSV or Parquet file. The first read happens server-side via
        DuckDB; large CSVs may take a few seconds to inspect.
      </p>
      <input
        type="file"
        accept=".csv,.parquet,.pq"
        data-testid="wizard-upload-input"
        onChange={(e) => setFile(e.target.files?.[0] ?? null)}
        disabled={mutation.isPending}
        className="block w-full text-sm text-gray-700"
      />
      {file && (
        <p className="text-xs text-gray-500" data-testid="wizard-upload-filename">
          Selected: <span className="font-mono">{file.name}</span> (
          {(file.size / 1024).toFixed(1)} KB)
        </p>
      )}
      {mutation.isPending && (
        <div className="text-xs text-gray-500" data-testid="wizard-upload-progress">
          Uploading… {progress}%
        </div>
      )}
      {message && (
        <div
          role="alert"
          data-testid="wizard-upload-error"
          className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
        >
          {message}
        </div>
      )}
      <button
        type="submit"
        data-testid="wizard-upload-submit"
        disabled={!file || mutation.isPending}
        className="inline-flex justify-center items-center rounded-md bg-indigo-600 px-3 py-2 text-sm font-medium text-white shadow-sm hover:bg-indigo-700 disabled:bg-indigo-300 disabled:cursor-not-allowed transition-colors"
      >
        {mutation.isPending ? "Uploading…" : "Upload and continue"}
      </button>
    </form>
  );
}

// ─── Step 2: Infer ──────────────────────────────────────────────────────────

function InferStep({
  upload,
  onInferred,
  onBack,
}: {
  upload: UploadResponse;
  onInferred: (inf: InferResponse) => void;
  onBack: () => void;
}) {
  const mutation = useMutation<InferResponse, ErrorResponse, string>({
    mutationFn: (uid) => inferDatasetSchema(uid),
    onSuccess: onInferred,
  });

  // Auto-trigger inference on mount the first time we hit this step.
  // Using a state guard rather than useEffect to avoid a double-fire
  // under React.StrictMode in dev.
  const [started, setStarted] = useState(false);
  if (!started) {
    setStarted(true);
    mutation.mutate(upload.upload_id);
  }

  const message = mutation.error
    ? isErrorResponse(mutation.error)
      ? mutation.error.message
      : "Schema inference failed."
    : null;

  return (
    <div
      data-testid="wizard-infer-step"
      className="rounded-lg border border-gray-200 bg-white p-5 shadow-sm space-y-3"
    >
      <h2 className="text-sm font-semibold text-gray-900">
        Step 2 of 4 — Inferring schema
      </h2>
      <p className="text-xs text-gray-500">
        Inspecting <span className="font-mono">{upload.filename}</span>{" "}
        ({(upload.size_bytes / 1024).toFixed(1)} KB) with DuckDB…
      </p>
      {mutation.isPending && (
        <div className="text-xs text-gray-500">Reading…</div>
      )}
      {message && (
        <div
          role="alert"
          data-testid="wizard-infer-error"
          className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
        >
          {message}
        </div>
      )}
      <div className="flex gap-2">
        <button
          type="button"
          onClick={onBack}
          data-testid="wizard-infer-back"
          className="inline-flex justify-center items-center rounded-md border border-gray-300 bg-white px-3 py-2 text-sm text-gray-700 hover:bg-gray-50"
        >
          Back
        </button>
        {mutation.isError && (
          <button
            type="button"
            onClick={() => mutation.mutate(upload.upload_id)}
            data-testid="wizard-infer-retry"
            className="inline-flex justify-center items-center rounded-md bg-indigo-600 px-3 py-2 text-sm font-medium text-white hover:bg-indigo-700"
          >
            Retry inference
          </button>
        )}
      </div>
    </div>
  );
}

// ─── Step 3: Configure ──────────────────────────────────────────────────────

interface ConfigureStepProps {
  upload: UploadResponse;
  inference: InferResponse;
  datasetForm: DatasetFormState;
  columnForm: ColumnFormState[];
  error: string | null;
  onDatasetChange: (patch: Partial<DatasetFormState>) => void;
  onColumnChange: (index: number, patch: Partial<ColumnFormState>) => void;
  onBack: () => void;
  onRegistered: (r: RegisterResponse) => void;
  onError: (msg: string | null) => void;
}

function buildColumnSpec(
  c: ColumnFormState,
  inferred: InferredColumn,
): ColumnSpec {
  const numericLike = c.type === "numeric" || c.type === "integer";
  const cmin = c.configured_min.trim() === "" ? null : Number(c.configured_min);
  const cmax = c.configured_max.trim() === "" ? null : Number(c.configured_max);
  const sens =
    c.default_sensitivity.trim() === ""
      ? null
      : Number(c.default_sensitivity);
  return {
    name: c.name,
    type: c.type,
    configured_min: numericLike ? cmin : null,
    configured_max: numericLike ? cmax : null,
    default_sensitivity: numericLike ? sens : null,
    forbidden: c.forbidden,
    description: c.description,
    categories: c.type === "categorical" ? inferred.distinct_values ?? [] : null,
  };
}

function ConfigureStep({
  upload,
  inference,
  datasetForm,
  columnForm,
  error,
  onDatasetChange,
  onColumnChange,
  onBack,
  onRegistered,
  onError,
}: ConfigureStepProps) {
  const [force, setForce] = useState(false);

  const mutation = useMutation<RegisterResponse, ErrorResponse, RegisterRequest>(
    {
      mutationFn: registerDataset,
      onSuccess: onRegistered,
      onError: (err) => {
        if (isErrorResponse(err)) {
          onError(err.message);
        } else {
          onError("Registration failed — try again.");
        }
      },
    },
  );

  function validate(): string | null {
    if (!datasetForm.dataset_id.trim()) return "Dataset ID is required.";
    if (!/^[a-zA-Z0-9_]+$/.test(datasetForm.dataset_id)) {
      return "Dataset ID may only contain letters, numbers, and underscores.";
    }
    if (!datasetForm.display_name.trim()) return "Display name is required.";
    if (!datasetForm.table_name.trim()) return "Table name is required.";
    if (datasetForm.epsilon_budget_total <= 0) {
      return "ε budget must be > 0.";
    }
    if (datasetForm.min_group_size < 1) {
      return "Min group size must be ≥ 1.";
    }
    if (datasetForm.allowed_aggregations.length === 0) {
      return "Pick at least one allowed aggregation.";
    }
    for (let i = 0; i < columnForm.length; i++) {
      const c = columnForm[i];
      if (c.type === "numeric" || c.type === "integer") {
        if (c.configured_min.trim() === "" || c.configured_max.trim() === "") {
          return `Column "${c.name}" needs both min and max bounds.`;
        }
        const lo = Number(c.configured_min);
        const hi = Number(c.configured_max);
        if (!Number.isFinite(lo) || !Number.isFinite(hi)) {
          return `Column "${c.name}" has non-numeric bounds.`;
        }
        if (lo >= hi) {
          return `Column "${c.name}": min must be strictly less than max.`;
        }
      }
    }
    return null;
  }

  function onSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const localError = validate();
    if (localError) {
      onError(localError);
      return;
    }
    onError(null);
    const cols: ColumnSpec[] = columnForm.map((c, i) =>
      buildColumnSpec(c, inference.columns[i]),
    );
    mutation.mutate({
      upload_id: upload.upload_id,
      dataset_id: datasetForm.dataset_id.trim(),
      display_name: datasetForm.display_name.trim(),
      description: datasetForm.description,
      table_name: datasetForm.table_name.trim(),
      row_count_approx: inference.row_count,
      epsilon_budget_total: datasetForm.epsilon_budget_total,
      min_group_size: datasetForm.min_group_size,
      allowed_aggregations: datasetForm.allowed_aggregations,
      columns: cols,
      force,
    });
  }

  function toggleAggregation(agg: string) {
    const cur = datasetForm.allowed_aggregations;
    const next = cur.includes(agg)
      ? cur.filter((a) => a !== agg)
      : [...cur, agg];
    onDatasetChange({ allowed_aggregations: next });
  }

  return (
    <form
      onSubmit={onSubmit}
      data-testid="wizard-configure-step"
      className="space-y-5"
    >
      <div className="rounded-lg border border-gray-200 bg-white p-5 shadow-sm space-y-3">
        <h2 className="text-sm font-semibold text-gray-900">
          Step 3 of 4 — Dataset configuration
        </h2>
        <p className="text-xs text-gray-500">
          Inferred {inference.columns.length} column(s) from{" "}
          {inference.row_count.toLocaleString()} row(s). Adjust as needed.
        </p>

        <div className="grid grid-cols-2 gap-3">
          <label className="block text-xs">
            <span className="block text-gray-700 mb-1">Dataset ID</span>
            <input
              type="text"
              data-testid="wizard-dataset-id"
              value={datasetForm.dataset_id}
              onChange={(e) => onDatasetChange({ dataset_id: e.target.value })}
              className="block w-full rounded-md border border-gray-300 px-2 py-1.5 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
          </label>
          <label className="block text-xs">
            <span className="block text-gray-700 mb-1">Table name</span>
            <input
              type="text"
              data-testid="wizard-table-name"
              value={datasetForm.table_name}
              onChange={(e) => onDatasetChange({ table_name: e.target.value })}
              className="block w-full rounded-md border border-gray-300 px-2 py-1.5 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
          </label>
          <label className="block text-xs col-span-2">
            <span className="block text-gray-700 mb-1">Display name</span>
            <input
              type="text"
              data-testid="wizard-display-name"
              value={datasetForm.display_name}
              onChange={(e) =>
                onDatasetChange({ display_name: e.target.value })
              }
              className="block w-full rounded-md border border-gray-300 px-2 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
          </label>
          <label className="block text-xs col-span-2">
            <span className="block text-gray-700 mb-1">Description</span>
            <textarea
              data-testid="wizard-description"
              value={datasetForm.description}
              onChange={(e) =>
                onDatasetChange({ description: e.target.value })
              }
              rows={2}
              className="block w-full rounded-md border border-gray-300 px-2 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
          </label>
          <label className="block text-xs">
            <span className="block text-gray-700 mb-1">ε budget total</span>
            <input
              type="number"
              step="0.1"
              min="0"
              data-testid="wizard-epsilon-budget"
              value={datasetForm.epsilon_budget_total}
              onChange={(e) =>
                onDatasetChange({
                  epsilon_budget_total: Number(e.target.value),
                })
              }
              className="block w-full rounded-md border border-gray-300 px-2 py-1.5 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
          </label>
          <label className="block text-xs">
            <span className="block text-gray-700 mb-1">Min group size</span>
            <input
              type="number"
              step="1"
              min="1"
              data-testid="wizard-min-group-size"
              value={datasetForm.min_group_size}
              onChange={(e) =>
                onDatasetChange({ min_group_size: Number(e.target.value) })
              }
              className="block w-full rounded-md border border-gray-300 px-2 py-1.5 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
          </label>
        </div>

        <div>
          <span className="block text-xs text-gray-700 mb-1">
            Allowed aggregations
          </span>
          <div className="flex flex-wrap gap-2" data-testid="wizard-aggregations">
            {ALLOWED_AGGREGATIONS.map((agg) => (
              <label
                key={agg}
                className="flex items-center gap-1.5 text-xs text-gray-700"
              >
                <input
                  type="checkbox"
                  data-testid={`wizard-agg-${agg}`}
                  checked={datasetForm.allowed_aggregations.includes(agg)}
                  onChange={() => toggleAggregation(agg)}
                />
                {agg}
              </label>
            ))}
          </div>
        </div>
      </div>

      <div className="rounded-lg border border-gray-200 bg-white p-5 shadow-sm space-y-3">
        <h3 className="text-sm font-semibold text-gray-900">Columns</h3>
        <table
          className="min-w-full text-xs"
          data-testid="wizard-columns-table"
        >
          <thead className="bg-gray-50 text-gray-700">
            <tr>
              <th className="px-2 py-1 text-left">Name</th>
              <th className="px-2 py-1 text-left">Type</th>
              <th className="px-2 py-1 text-left">Min</th>
              <th className="px-2 py-1 text-left">Max</th>
              <th className="px-2 py-1 text-left">Sensitivity</th>
              <th className="px-2 py-1 text-left">Forbidden</th>
              <th className="px-2 py-1 text-left">Description</th>
            </tr>
          </thead>
          <tbody>
            {columnForm.map((c, i) => {
              const inferred = inference.columns[i];
              const numericLike = c.type === "numeric" || c.type === "integer";
              return (
                <tr key={c.name} data-testid={`wizard-column-row-${c.name}`}>
                  <td className="px-2 py-1 font-mono">{c.name}</td>
                  <td className="px-2 py-1">
                    <select
                      data-testid={`wizard-column-type-${c.name}`}
                      value={c.type}
                      onChange={(e) =>
                        onColumnChange(i, {
                          type: e.target.value as ColumnType,
                        })
                      }
                      className="rounded border border-gray-300 px-1 py-0.5 text-xs"
                    >
                      {COLUMN_TYPES.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td className="px-2 py-1">
                    <input
                      type="number"
                      step="any"
                      data-testid={`wizard-column-min-${c.name}`}
                      value={c.configured_min}
                      onChange={(e) =>
                        onColumnChange(i, { configured_min: e.target.value })
                      }
                      disabled={!numericLike}
                      placeholder={
                        inferred.observed_min !== null
                          ? String(inferred.observed_min)
                          : "—"
                      }
                      className="w-24 rounded border border-gray-300 px-1 py-0.5 text-xs font-mono disabled:bg-gray-100"
                    />
                  </td>
                  <td className="px-2 py-1">
                    <input
                      type="number"
                      step="any"
                      data-testid={`wizard-column-max-${c.name}`}
                      value={c.configured_max}
                      onChange={(e) =>
                        onColumnChange(i, { configured_max: e.target.value })
                      }
                      disabled={!numericLike}
                      placeholder={
                        inferred.observed_max !== null
                          ? String(inferred.observed_max)
                          : "—"
                      }
                      className="w-24 rounded border border-gray-300 px-1 py-0.5 text-xs font-mono disabled:bg-gray-100"
                    />
                  </td>
                  <td className="px-2 py-1">
                    <input
                      type="number"
                      step="any"
                      data-testid={`wizard-column-sens-${c.name}`}
                      value={c.default_sensitivity}
                      onChange={(e) =>
                        onColumnChange(i, {
                          default_sensitivity: e.target.value,
                        })
                      }
                      disabled={!numericLike}
                      className="w-24 rounded border border-gray-300 px-1 py-0.5 text-xs font-mono disabled:bg-gray-100"
                    />
                  </td>
                  <td className="px-2 py-1 text-center">
                    <input
                      type="checkbox"
                      data-testid={`wizard-column-forbidden-${c.name}`}
                      checked={c.forbidden}
                      onChange={(e) =>
                        onColumnChange(i, { forbidden: e.target.checked })
                      }
                    />
                  </td>
                  <td className="px-2 py-1">
                    <input
                      type="text"
                      data-testid={`wizard-column-desc-${c.name}`}
                      value={c.description}
                      onChange={(e) =>
                        onColumnChange(i, { description: e.target.value })
                      }
                      className="w-40 rounded border border-gray-300 px-1 py-0.5 text-xs"
                    />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>

        <details>
          <summary className="cursor-pointer text-xs text-gray-600">
            Sample rows ({inference.sample_rows.length})
          </summary>
          <pre
            className="mt-2 max-h-48 overflow-auto rounded border border-gray-200 bg-gray-50 p-2 text-[11px] font-mono"
            data-testid="wizard-sample-rows"
          >
            {JSON.stringify(inference.sample_rows, null, 2)}
          </pre>
        </details>
      </div>

      {error && (
        <div
          role="alert"
          data-testid="wizard-configure-error"
          className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
        >
          {error}
        </div>
      )}

      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={onBack}
          data-testid="wizard-configure-back"
          className="inline-flex justify-center items-center rounded-md border border-gray-300 bg-white px-3 py-2 text-sm text-gray-700 hover:bg-gray-50"
        >
          Back
        </button>
        <label className="flex items-center gap-1.5 text-xs text-gray-600">
          <input
            type="checkbox"
            data-testid="wizard-force"
            checked={force}
            onChange={(e) => setForce(e.target.checked)}
          />
          Force overwrite (bypass bounds + column-set guardrails)
        </label>
        <button
          type="submit"
          data-testid="wizard-configure-submit"
          disabled={mutation.isPending}
          className="inline-flex justify-center items-center rounded-md bg-indigo-600 px-3 py-2 text-sm font-medium text-white shadow-sm hover:bg-indigo-700 disabled:bg-indigo-300 disabled:cursor-not-allowed transition-colors"
        >
          {mutation.isPending ? "Registering…" : "Register dataset"}
        </button>
      </div>
    </form>
  );
}

// ─── Step 4: Registered ─────────────────────────────────────────────────────

function RegisteredStep({
  receipt,
  onAnother,
}: {
  receipt: RegisterResponse;
  onAnother: () => void;
}) {
  const navigate = useNavigate();
  return (
    <div
      data-testid="wizard-registered-step"
      className="rounded-lg border border-emerald-200 bg-emerald-50 p-5 shadow-sm space-y-3"
    >
      <h2 className="text-sm font-semibold text-emerald-900">
        Step 4 of 4 — Registered
      </h2>
      <dl className="text-xs text-emerald-900 grid grid-cols-[140px_1fr] gap-y-1">
        <dt className="text-emerald-700">Dataset ID</dt>
        <dd className="font-mono">{receipt.dataset_id}</dd>
        <dt className="text-emerald-700">Table</dt>
        <dd className="font-mono">{receipt.table_name}</dd>
        <dt className="text-emerald-700">Parquet</dt>
        <dd className="font-mono">{receipt.parquet_path}</dd>
        <dt className="text-emerald-700">Rows</dt>
        <dd className="font-mono">{receipt.row_count.toLocaleString()}</dd>
        <dt className="text-emerald-700">Audit event</dt>
        <dd className="font-mono">{receipt.audit_event}</dd>
      </dl>
      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => navigate("/dashboard")}
          data-testid="wizard-open-builder"
          className="inline-flex justify-center items-center rounded-md bg-emerald-600 px-3 py-2 text-sm font-medium text-white hover:bg-emerald-700"
        >
          Open in Query Builder
        </button>
        <button
          type="button"
          onClick={onAnother}
          data-testid="wizard-register-another"
          className="inline-flex justify-center items-center rounded-md border border-emerald-300 bg-white px-3 py-2 text-sm text-emerald-800 hover:bg-emerald-50"
        >
          Register another
        </button>
        <Link
          to="/admin/users"
          className="inline-flex justify-center items-center rounded-md border border-gray-300 bg-white px-3 py-2 text-sm text-gray-700 hover:bg-gray-50"
        >
          Back to admin
        </Link>
      </div>
    </div>
  );
}

// ─── Layout + page ──────────────────────────────────────────────────────────

function AdminLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-gray-50">
      <header className="bg-white border-b border-gray-200 px-6 py-3 flex items-center gap-3">
        <span className="font-semibold text-gray-900 text-sm tracking-tight">
          PrivacyLens · Admin
        </span>
        <AdminNav />
        <div className="flex-1" />
        <ThemeToggle />
        <UserMenu />
      </header>
      <main className="max-w-screen-lg mx-auto px-6 py-6">{children}</main>
    </div>
  );
}

export function AdminDatasetWizardPage() {
  const [state, dispatch] = useReducer(reducer, {
    step: "upload",
    error: null,
  } as WizardState);

  return (
    <AdminLayout>
      <h1 className="text-base font-semibold text-gray-900 mb-4">
        Onboard a dataset
      </h1>

      {state.step === "upload" && (
        <UploadStep
          error={state.error}
          onUploaded={(u) => dispatch({ type: "uploaded", upload: u })}
        />
      )}
      {state.step === "infer" && (
        <InferStep
          upload={state.upload}
          onInferred={(inf) =>
            dispatch({ type: "inference_done", inference: inf })
          }
          onBack={() => dispatch({ type: "back_to_upload" })}
        />
      )}
      {state.step === "configure" && (
        <ConfigureStep
          upload={state.upload}
          inference={state.inference}
          datasetForm={state.datasetForm}
          columnForm={state.columnForm}
          error={state.error}
          onDatasetChange={(patch) =>
            dispatch({ type: "set_dataset_form", patch })
          }
          onColumnChange={(index, patch) =>
            dispatch({ type: "set_column_form", index, patch })
          }
          onBack={() => dispatch({ type: "back_to_infer" })}
          onRegistered={(r) => dispatch({ type: "registered", receipt: r })}
          onError={(error) => dispatch({ type: "set_error", error })}
        />
      )}
      {state.step === "registered" && (
        <RegisteredStep
          receipt={state.receipt}
          onAnother={() => dispatch({ type: "back_to_upload" })}
        />
      )}
    </AdminLayout>
  );
}
