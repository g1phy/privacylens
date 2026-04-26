/**
 * Admin API client — Phase B.
 *
 * Thin wrappers over the shared axios instance for the admin-only
 * endpoints (`/v1/admin/users`, `/v1/admin/datasets/*`). Kept here
 * rather than in `lib/api.ts` so the regular routes don't pull in the
 * upload / multipart machinery they don't need.
 *
 * All wrappers return a typed Promise of the response body — they
 * piggyback on the response interceptor's data unwrapping so the call
 * site never has to reach into `.data`.
 *
 * The wire shapes mirror the Pydantic models in
 * `app/api/admin_users.py` and `app/api/admin_datasets.py`. They are
 * NOT generated from OpenAPI today — `make generate-types` ran before
 * Phase B; regenerate when those endpoints land in the spec.
 */
import api, { apiGet, apiPost } from "./api";
import type { Role } from "./auth";

// ─── Users ──────────────────────────────────────────────────────────────────

export interface UserSummary {
  user_id: string;
  username: string;
  role: Role;
  tenant_id: string;
  /** ISO-8601 timestamp from `User.created_at`. */
  created_at: string;
}

export interface UsersListResponse {
  users: UserSummary[];
}

export interface CreateUserRequest {
  username: string;
  password: string;
  role: Role;
}

export function listUsers(): Promise<UsersListResponse> {
  return apiGet<UsersListResponse>("/v1/admin/users");
}

export function createUser(body: CreateUserRequest): Promise<UserSummary> {
  return apiPost<UserSummary, CreateUserRequest>("/v1/admin/users", body);
}

// ─── Dataset upload ─────────────────────────────────────────────────────────

export interface UploadResponse {
  upload_id: string;
  filename: string;
  size_bytes: number;
  /** Lower-cased extension with leading dot (".csv" / ".parquet" / ".pq"). */
  extension: string;
}

/**
 * Upload a CSV or Parquet file to the staging dir. Multipart
 * `multipart/form-data`; we override the shared instance's default
 * `application/json` content-type so axios sets the boundary header.
 *
 * Optional `onProgress` callback fires as the browser uploads each
 * chunk — the wizard wires it to a progress bar so the user knows
 * the request is moving for big files. Cancellation is intentionally
 * out of scope for Phase B (the wizard doesn't yet have an Abort
 * button); callers can fall back to navigating away to abandon.
 */
export function uploadDataset(
  file: File,
  onProgress?: (pct: number) => void,
): Promise<UploadResponse> {
  const form = new FormData();
  form.append("file", file);
  return api
    .post("/v1/admin/datasets/uploads", form, {
      headers: {
        // Override the json default — axios will set the multipart
        // boundary itself when this is unset/blank, so we send
        // `undefined` to remove the inherited header entirely.
        "Content-Type": undefined,
      },
      onUploadProgress: (evt) => {
        if (!onProgress || !evt.total) return;
        onProgress(Math.round((evt.loaded / evt.total) * 100));
      },
    })
    .then((res) => res as unknown as UploadResponse);
}

// ─── Schema inference ───────────────────────────────────────────────────────

export type ColumnType = "numeric" | "integer" | "categorical" | "text";

export interface InferredColumn {
  name: string;
  inferred_type: ColumnType;
  duckdb_type: string;
  observed_min: number | null;
  observed_max: number | null;
  null_count: number;
  distinct_count: number;
  /** Set only for small-cardinality text/categorical columns. */
  distinct_values: string[] | null;
  suggested_min: number | null;
  suggested_max: number | null;
}

export interface InferResponse {
  upload_id: string;
  row_count: number;
  columns: InferredColumn[];
  sample_rows: Record<string, unknown>[];
}

export function inferDatasetSchema(uploadId: string): Promise<InferResponse> {
  return apiPost<InferResponse>(
    `/v1/admin/datasets/uploads/${encodeURIComponent(uploadId)}/infer`,
  );
}

// ─── Register ───────────────────────────────────────────────────────────────

export interface ColumnSpec {
  name: string;
  type: ColumnType;
  configured_min: number | null;
  configured_max: number | null;
  default_sensitivity: number | null;
  forbidden: boolean;
  description: string;
  categories: string[] | null;
}

export interface RegisterRequest {
  upload_id: string;
  dataset_id: string;
  display_name: string;
  description: string;
  table_name: string;
  row_count_approx: number;
  epsilon_budget_total: number;
  min_group_size: number;
  allowed_aggregations: string[];
  columns: ColumnSpec[];
  force: boolean;
}

export interface RegisterResponse {
  dataset_id: string;
  table_name: string;
  parquet_path: string;
  row_count: number;
  /** "dataset_registered" | "dataset_replaced" */
  audit_event: string;
}

export function registerDataset(
  body: RegisterRequest,
): Promise<RegisterResponse> {
  return apiPost<RegisterResponse, RegisterRequest>(
    "/v1/admin/datasets",
    body,
  );
}
