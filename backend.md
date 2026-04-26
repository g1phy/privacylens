# PrivacyLens Backend — Design Notes

This file is the running design companion to the backend package. The
README lists **what** ships and how to run it; this document explains
**why** each piece is shaped the way it is. Sections track the same
"Phase A / Phase B" cadence as the frontend doc — Phase A is the
smallest amount of code that is honest enough to demo and ship; Phase
B is the SSO / refresh-token / multi-tenant-admin layer that follows.

---

## Authentication API

### Login endpoint

`POST /v1/auth/login` is the single entry point. It accepts a JSON
body matching the `LoginRequest` Pydantic model:

```json
{ "username": "analyst@demo.local", "password": "demo" }
```

and returns a `LoginResponse`:

```json
{
  "access_token": "<jwt>",
  "token_type": "bearer",
  "user_id":   "u-001",
  "tenant_id": "t-demo",
  "username":  "analyst@demo.local",
  "role":      "ANALYST"
}
```

Auth failure returns the same normalized `ErrorResponse` envelope
(`{ "error": { "code": "...", "message": "...", "request_id": "..." } }`)
as every other endpoint. We return `401` with code
`invalid_credentials` for both unknown-user and bad-password cases —
no enumeration disclosure.

`GET /v1/auth/me` echoes the identity carried by the bearer token
(or, in dev mode, by `X-User-Id` / `X-Tenant-Id` / `X-Role` headers),
so the frontend can re-bootstrap a session without trusting the
locally-decoded JWT.

### JWT claims

Tokens are signed with HS256 and carry the minimum we need for
authorisation:

| Claim | Source | Used by |
|-------|--------|---------|
| `sub` | `User.user_id` | request scoping |
| `tenant_id` | `User.tenant_id` | row-level filtering |
| `username` | `User.username` | UI chrome only |
| `role` | `User.role` (`ADMIN`/`ANALYST`/`AUDITOR`) | RBAC checks |
| `iat` / `exp` | issued at + `access_token_expire_minutes` | expiry |

There is **no refresh token** in Phase A. Token lifetime defaults to
24 h (`access_token_expire_minutes: int = 60 * 24`). The frontend
treats an expired token as logged-out and redirects to `/login`.

### Password hashing

Passwords are hashed with PBKDF2-HMAC-SHA256 at 240,000 iterations
(`app/core/auth.py::hash_password`). The stored format is
`pbkdf2_sha256$240000$<salt_b64>$<hash_b64>`. `verify_password` uses
`hmac.compare_digest` for constant-time comparison. We deliberately
avoid bcrypt/argon2 to keep the dependency surface small; PBKDF2 at
240k iterations is OWASP's 2024 minimum for SHA-256.

### `AUTH_DEV_MODE`

When `AUTH_DEV_MODE=true` (default for tests and local dev), the
`get_current_identity` dependency accepts an identity carried in
`X-User-Id` / `X-Tenant-Id` / `X-Role` headers and skips JWT
verification entirely. This exists so:

1. Backend tests can call protected endpoints without minting tokens
   on every request.
2. `curl` exploration is friction-free during local development.
3. The frontend dev experience does **not** depend on the dev-mode
   header path — the login form is the canonical path even in local
   dev (we ship seeded users so it Just Works).

The dev-mode bypass is **never** active in production. See "Production
startup guards" below.

### Production startup guards

`app/main.py` runs two guards before constructing the FastAPI app.
Both raise `RuntimeError` (process exits non-zero) when violated, so
a misconfigured prod deployment fails loudly at startup rather than
silently serving with no auth:

1. **`AUTH_DEV_MODE=true` is forbidden in production.** If
   `settings.env == "production"` and `settings.auth_dev_mode is
   True`, we refuse to boot. This is the single most dangerous
   misconfiguration possible — a prod server that trusts client
   headers as identity — so it gets its own check.

2. **Default JWT secret is forbidden in production.** If
   `settings.env == "production"` and `settings.jwt_secret` is the
   shipped default (`"dev-secret-change-in-production"`) or shorter
   than 32 bytes, we refuse to boot. This catches the
   `docker run` ... where someone forgot to pass `JWT_SECRET`.

`settings.env` is a new field (default `"development"`) read from
the `ENV` environment variable. The two guards do **not** fire when
`ENV` is unset or set to anything other than `"production"`, so
local dev and CI continue to work unchanged.

---

## Dataset Registration / Onboarding

### CLI behavior

`scripts/register_dataset.py` is the canonical admin entry point for
publishing a Parquet file to PrivacyLens. It is intentionally a CLI
(no UI in Phase A) because dataset registration is an audit-bearing
admin operation that should leave a paper trail in shell history,
not a clickable button. Invocation:

```bash
python -m scripts.register_dataset \
  --config datasets/employees_demo.yaml \
  [--force] [--archive] [--dry-run] [--skip-bounds-check]
```

### Bounds validation

For every numeric column declared in the config, the CLI scans the
underlying Parquet via DuckDB and reports:

- whether the empirical `[min, max]` is **wholly inside** the
  declared `clipping_bounds`,
- the count of rows that would be clipped, and
- the percent of rows clipped.

The CLI **fails** (exit 2) when any column has > 1% of rows outside
its declared bounds, unless `--skip-bounds-check` is passed. This is
the cheapest possible check that catches the "I copy-pasted
salary bounds and forgot to update them" footgun, which produces a
DP result that *looks* correct but is silently saturated.

### No silent replacement

If a dataset with the same `dataset_id` already exists and the
**column set differs** (added, removed, or renamed columns; changed
clipping bounds; changed type), `upsert` refuses to write and prints
a structured diff. The admin must pass `--force` to override. This
prevents the "I edited my YAML and now `q.salary` means something
completely different" footgun, which is the worst-case DP failure
mode (silently changing the meaning of a column under live queries).

When the column set is **unchanged**, the upsert proceeds (e.g.
swapping the underlying Parquet to a refreshed snapshot is a normal
operation that doesn't require `--force`).

### Registration receipt

On successful registration the CLI prints a structured receipt to
stdout:

```
✓ Dataset registered: employees_demo
  table_name:        employees_demo
  rows (approx):     1,000
  columns:           7  (3 numeric, 2 categorical, 2 date)
  bounds check:      passed (0.00% rows clipped)
  ε budget:          1.000
  min group size:    50
  allowed aggs:      count, sum, mean, percentile, histogram
  audit event:       dataset_registered  (audit_id=…)
```

The receipt is the human-readable counterpart to the audit event;
the analyst running the CLI can paste it into a deploy log without
having to query the audit store.

### Audit events

Three new event types are emitted via `audit_store.record_query`,
distinguished by the `event_type` field:

| Event | When | Payload includes |
|-------|------|------------------|
| `dataset_registered` | new `dataset_id` | dataset_id, table_name, column count, bounds-check summary |
| `dataset_replaced`   | existing dataset, `--force` after column-set diff | dataset_id, diff summary, prior column count, new column count |
| `dataset_archived`   | `--archive` | dataset_id, table_name, archived_at timestamp |

These piggy-back on the existing audit table so the same `/v1/audit`
endpoint surfaces dataset operations alongside query events. Auditors
can now answer "when did this column appear / change?" with one query.

### Archived datasets

The `datasets` table gains a nullable `archived_at: datetime` column
(migration 0009). When set:

- `GET /v1/datasets` filters the row out (the frontend dataset
  picker no longer shows it).
- `GET /v1/datasets/{id}/schema` returns `404` for archived ids.
- The underlying Parquet view is **not** dropped — historical audit
  rows that reference the dataset are still resolvable. We preserve
  the row so foreign-key-equivalent lookups still work.
- Re-registering the same `dataset_id` clears `archived_at`
  (un-archive on overwrite, which matches admin intuition).

`--archive` is the only Phase A way to set `archived_at`. There is no
unarchive flag (re-register to bring it back); there is no hard
delete from the CLI (do it manually in psql if you must).

---

## Admin User Management API  (Phase B)

Phase B adds a single admin surface for creating and listing operator
accounts. Public signup, password reset, and SSO are deliberately out
of scope — the goal is to remove the only operation today that
requires SSH-ing into a box and running a Python script.

### Endpoints

| Method | Path | Required role |
|--------|------|---------------|
| `GET`  | `/v1/admin/users` | `ADMIN` |
| `POST` | `/v1/admin/users` | `ADMIN` |

Both endpoints are mounted under the existing API prefix and share
the canonical RBAC guard (`require_roles(*ADMIN_ROLES)` from
`app/core/rbac.py`). A non-admin caller receives `403` with code
`forbidden`; an unauthenticated caller receives the usual `401`.

### `GET /v1/admin/users`

Returns the list of users in the caller's tenant **plus** every user
with the same `tenant_id` (Phase B is single-tenant; cross-tenant
filtering will land with the IAM phase). Response shape:

```json
{
  "users": [
    {
      "user_id":    "8e9c…-uuid",
      "username":   "analyst@demo.local",
      "tenant_id":  "demo",
      "role":       "ANALYST",
      "created_at": "2026-04-25T12:00:00Z"
    }
  ]
}
```

`password_hash` is **never** returned. The list is ordered by
`created_at DESC` so the most recently provisioned operator is at
the top.

### `POST /v1/admin/users`

Request body:

```json
{
  "username":  "newhire@demo.local",
  "password":  "<plaintext, ≥ 8 chars>",
  "role":      "ANALYST",
  "tenant_id": "demo"
}
```

Validation:

- `username` — non-empty, ≤ 100 chars; must be unique across all
  users (the DB enforces this with the existing `unique=True`
  constraint on `User.username`).
- `password` — non-empty, ≥ 8 chars. Stored only as a PBKDF2-SHA256
  hash via the existing `app.core.auth.hash_password`.
- `role` — must be one of `ADMIN`, `ANALYST`, `AUDITOR`. Anything
  else is rejected at the Pydantic layer with `422`.
- `tenant_id` — non-empty string. Phase B does not authorise
  cross-tenant provisioning, but the field is accepted for future
  IAM expansion.

Response (201):

```json
{
  "user_id":    "uuid",
  "username":   "newhire@demo.local",
  "tenant_id":  "demo",
  "role":       "ANALYST",
  "created_at": "2026-04-25T12:00:00Z"
}
```

### Duplicate username

The unique index on `User.username` is the source of truth. The
endpoint catches `IntegrityError` and returns `409` with body:

```json
{
  "error":      "duplicate_username",
  "message":    "A user with this username already exists.",
  "details":    { "username": "newhire@demo.local" },
  "request_id": "..."
}
```

### Audit event

Every successful `POST` writes one audit row via
`audit_store.record_query` with:

| Field | Value |
|-------|-------|
| `event_type` | `user_created` |
| `dataset_id` | `""`  (no dataset context) |
| `query_id`   | `user:<new_user_id>` |
| `tenant_id`  | acting admin's `tenant_id` |
| `user_id`    | acting admin's `user_id` |
| `epsilon_spent` | `0.0` |
| `query_fingerprint` | `user_create:<sha256(username|role|tenant)[:16]>` |

The created user's id, username, role, and tenant are recorded so
the audit log answers "who provisioned whom" without joining tables.
We piggy-back on the same audit table the rest of the system uses;
no schema changes required.

### Out of scope for Phase B

- Editing or deleting users (read-only after creation; replace by
  creating a new account and ignoring the old one)
- Password reset by the user themselves (admin re-provisions)
- Token revocation list (tokens expire naturally at
  `access_token_expire_minutes`)
- Per-tenant admin scoping (today an admin can list any tenant's
  users; tightening this is on the IAM-phase backlog)

---

## Dataset Upload / Inference API  (Phase B)

Phase B replaces the "SSH in and run a Python script" onboarding
path with a three-step admin API. The CLI from Phase A
(`scripts.register_dataset`) keeps working — the new endpoints share
the same `dataset_repository.register()` / `validate_bounds()`
backbone, so a dataset onboarded via the API is indistinguishable
from one onboarded via the CLI.

### Endpoints

| Method | Path | Required role |
|--------|------|---------------|
| `POST` | `/v1/admin/datasets/uploads` | `ADMIN` |
| `POST` | `/v1/admin/datasets/uploads/{upload_id}/infer` | `ADMIN` |
| `POST` | `/v1/admin/datasets` | `ADMIN` |

### `POST /v1/admin/datasets/uploads` — staging upload

Multipart `file=@…` upload. Accepted formats: **CSV** (`.csv`) and
**Parquet** (`.parquet`). The endpoint:

1. Reads the file into a per-process staging directory
   (`settings.dataset_upload_dir`, default `data/uploads/`).
2. Streams the body to disk in a 1 MiB-chunked loop; rejects with
   `413 file_too_large` once `settings.dataset_upload_max_bytes`
   (default `200 * 1024 * 1024` = 200 MiB) is exceeded.
3. Generates a random `upload_id` (URL-safe, 16 bytes) and returns
   it along with the inferred file type and detected size:

```json
{
  "upload_id":    "T4K-…",
  "file_type":    "csv",   // or "parquet"
  "size_bytes":   1234567,
  "filename":     "salaries.csv"
}
```

The staging path is `<dataset_upload_dir>/<upload_id>.<ext>`. The
file is **not** registered as a DuckDB view at this point — that
happens during `/v1/admin/datasets`. Stale staging files older than
`settings.dataset_upload_ttl_seconds` (default 24 h) can be reaped
manually; Phase B does not ship a background reaper.

Errors:
- `400 unsupported_file_type` — extension is neither `.csv` nor
  `.parquet`.
- `400 invalid_file` — file empty, or DuckDB cannot read it.
- `413 file_too_large` — see above.
- `403 forbidden` — non-admin caller.

### `POST /v1/admin/datasets/uploads/{upload_id}/infer` — schema preview

Inspects the staged file using DuckDB and returns enough information
for the wizard's *Configure* step:

```json
{
  "upload_id":   "T4K-…",
  "file_type":   "csv",
  "row_count":   15234,
  "columns": [
    {
      "name":           "salary",
      "inferred_type":  "numeric",
      "observed_min":   18500.0,
      "observed_max":   312000.0,
      "distinct_count": 8743,
      "null_count":     12
    },
    {
      "name":           "department",
      "inferred_type":  "categorical",
      "observed_min":   null,
      "observed_max":   null,
      "distinct_count": 14,
      "null_count":     0
    }
  ],
  "sample_rows": [
    { "salary": 45000, "department": "Eng" },
    { "salary": 67500, "department": "HR"  }
  ]
}
```

Inference rules:
- DuckDB-detected types `BIGINT`/`INTEGER`/`HUGEINT` → `integer`.
- DuckDB-detected types `DOUBLE`/`FLOAT`/`DECIMAL` → `numeric`.
- DuckDB-detected types `VARCHAR`/`TEXT` with `distinct_count ≤ 50`
  → `categorical`. Otherwise → `text`.
- `observed_min` / `observed_max` are populated only for `integer`
  and `numeric` columns; ignored otherwise.
- `distinct_count` is computed exactly when the column has
  ≤ `settings.dataset_inference_distinct_cap` (default 1000) rows
  scanned, otherwise reported as `null` to keep the call cheap.
- `sample_rows` is the first 10 rows from `LIMIT 10` — never a
  random sample (so the preview is deterministic and reproducible).

DuckDB is invoked once via `read_csv_auto('<path>')` for CSV and
`read_parquet('<path>')` for Parquet. The call is bounded by
DuckDB's default memory limits; no PrivacyLens budget is charged
because no data leaves the admin's session.

Errors:
- `404 upload_not_found` — staging file missing or expired.
- `400 invalid_file` — DuckDB read fails.
- `403 forbidden` — non-admin caller.

### `POST /v1/admin/datasets` — register from upload

Takes the `upload_id` plus the configured schema and registers the
dataset. Request body:

```json
{
  "upload_id":  "T4K-…",
  "config": {
    "dataset_id":           "salaries_2026",
    "display_name":         "Salaries 2026",
    "description":          "Updated annual salary survey.",
    "table_name":           "salaries_2026",
    "row_count_approx":     15234,
    "epsilon_budget_total": 5.0,
    "min_group_size":       10,
    "allowed_aggregations": ["count", "sum", "mean", "histogram"],
    "columns": [
      {
        "name":                "salary",
        "type":                "numeric",
        "configured_min":      20000,
        "configured_max":      300000,
        "default_sensitivity": 280000,
        "forbidden":           false
      },
      {
        "name":       "department",
        "type":       "categorical",
        "categories": ["Eng", "HR", "Finance"]
      }
    ]
  },
  "force": false
}
```

Behaviour:

1. Resolve the staging file from `upload_id`. CSV uploads are
   converted to Parquet on disk (`<upload_id>.parquet`) before
   registration, because `dataset_repository` and the DuckDB view
   layer are Parquet-only. The conversion is a one-shot
   `COPY (SELECT * FROM read_csv_auto('<csv>')) TO '<parquet>'
   (FORMAT PARQUET)`.
2. Move the resulting Parquet file from staging to the live data
   directory (`settings.dataset_data_dir`, default `data/`) using
   the registered `dataset_id` as the filename. The
   `parquet_path` field on the persisted `DatasetConfig` points at
   the live path.
3. Run `dataset_bounds.validate_bounds(cfg, parquet_path=...,
   force=force)`. Bounds violations raise `BoundsViolationError`
   which the endpoint maps to `400 bounds_violation` with the
   structured report in `details.violations`.
4. Call `dataset_repository.register(cfg, force=force,
   actor_tenant_id=identity.tenant_id,
   actor_user_id=identity.user_id)`.
5. Re-register the parquet in DuckDB via
   `register_parquet_view(cfg.table_name, Path(cfg.parquet_path))`
   so the dataset is queryable immediately — no backend restart
   required.
6. Return the receipt:

```json
{
  "dataset_id":    "salaries_2026",
  "table_name":    "salaries_2026",
  "rows_approx":   15234,
  "event_type":    "dataset_registered",  // or "dataset_replaced"
  "was_archived":  false,
  "column_diff":   null,                  // present if "dataset_replaced"
  "bounds_summary": "passed (0.00% rows clipped)"
}
```

The audit event written by `dataset_repository.register()` is
already `dataset_registered` / `dataset_replaced` — no new event
type is needed. The audit row's `user_id` and `tenant_id` carry the
acting admin's identity, so the audit log shows *who* uploaded the
dataset.

### Error behaviour

| Condition | Status | `error` code |
|-----------|--------|--------------|
| Non-admin caller | 403 | `forbidden` |
| Unknown `upload_id` | 404 | `upload_not_found` |
| Unsupported file type | 400 | `unsupported_file_type` |
| Invalid file (DuckDB read fails) | 400 | `invalid_file` |
| File exceeds size limit | 413 | `file_too_large` |
| Bounds violation | 400 | `bounds_violation` |
| Duplicate `dataset_id` (column set differs, no `force`) | 409 | `dataset_schema_conflict` |
| Bounds error inside DuckDB (e.g. column type mismatch) | 400 | `inference_failed` |

A duplicate `dataset_id` with the **same** column set is treated as
a safe upsert (audit `dataset_registered`) — matching CLI Phase A
behaviour; the wizard surfaces this case with a confirmation banner
rather than an error.

### What carries over from Phase A

- `validate_bounds`, `dataset_repository.register`,
  `compute_column_diff`, `DatasetSchemaConflictError`, archived-row
  filtering, the audit event types — all unchanged.
- The CLI (`scripts.register_dataset`) still works for backend-only
  workflows; it shares `dataset_repository.register()` with the new
  endpoint.

---

## Cross-cutting concerns

### Audit trail completeness

Every state-mutating admin action — login is read-only, query
submission is already audited, dataset registration is now audited,
**and user provisioning is now audited** — appears in the audit log
with a `request_id` and `actor` identity. The audit log is the
single source of truth for "who did what and when" and is the
artefact a reviewer reads first.

### Failure modes

The two startup guards (above) are intentionally fail-fast. Every
other failure path returns a structured `ErrorResponse` with a
machine-readable code, never a stack trace. The CLI mirrors this:
exit code 2 for validation failures, exit code 1 for unexpected
errors, structured stderr output for both.

### What's deliberately not in Phase B

- Refresh tokens / token rotation
- Public signup / self-service password reset
- SSO (OIDC / SAML)
- Editing or deleting existing users
- A dataset version-pinning UI
- A full policy editor (allowed-aggregations / governance rules
  beyond what the wizard exposes)
- Per-tenant admin self-service
- Hard-delete of datasets

These are valuable; none are on the critical path to a
demo-able, honestly-deployable backend. Phase B closes the
"datasets onboard via SSH-only" and "users provision via SSH-only"
gaps, which are the two operations a non-engineer reviewer
expects to do from the UI.
