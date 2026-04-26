"""
Admin dataset upload + inference + register — Phase B.

Three routes, all ADMIN-only:

    POST /v1/admin/datasets/uploads               (multipart, CSV/Parquet)
    POST /v1/admin/datasets/uploads/{id}/infer    (DuckDB schema inference)
    POST /v1/admin/datasets                       (validate + register)

Lifecycle of a single dataset onboarding:

  1. The wizard POSTs the raw file to ``/uploads`` as multipart. We
     stream chunks to a staging file in ``settings.dataset_upload_dir``
     and stop at ``settings.dataset_upload_max_bytes`` (HTTP 413). The
     upload ID is a 16-byte URL-safe token; the file extension is
     preserved so the inference step knows which DuckDB reader to use.

  2. The wizard POSTs ``/uploads/{id}/infer``. We fire DuckDB at the
     staging file:
       * ``read_csv_auto(?)`` for CSV (typed inference, header auto)
       * ``read_parquet(?)`` for Parquet
     For each column we read DuckDB's inferred type, observed min/max
     for numerics, distinct-value counts (capped at
     ``settings.dataset_inference_distinct_cap``), and a 5-row sample.
     The wizard uses these defaults to pre-fill the bounds form.

  3. The wizard POSTs the final ``DatasetConfig`` to ``/datasets``. We:
       * convert CSV→Parquet via ``COPY (SELECT * FROM read_csv_auto(?))
         TO ? (FORMAT PARQUET)`` if needed, so the persisted
         ``parquet_path`` is always Parquet (matches the rest of the
         pipeline).
       * call ``validate_bounds(...)`` against the final Parquet (this
         is the same validator the CLI uses).
       * call ``dataset_repository.register(...)`` so the audit event
         and persisted state are byte-equal to the CLI path.
       * call ``register_parquet_view(...)`` so the dataset is
         immediately query-able without a backend restart.

Errors are mapped to structured response envelopes the wizard can render:

    file_too_large           — payload exceeded dataset_upload_max_bytes
    unsupported_format       — extension is not .csv / .parquet / .pq
    upload_not_found         — staging file expired or never existed
    inference_failed         — DuckDB couldn't read the file at all
    bounds_violation         — user-configured bounds don't contain data
    schema_conflict          — dataset_id exists with a different column set

We deliberately do *not* clean up the staging file on register success —
the operator can re-run inference if they realise they want different
bounds before the wizard times out. Cleanup happens via TTL pruner.
"""
from __future__ import annotations

import logging
import os
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import duckdb
from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.core import dataset_repository
from app.core.dataset_bounds import BoundsViolationError, validate_bounds
from app.core.dataset_registry import ColumnConfig, DatasetConfig
from app.core.duckdb_conn import register_parquet_view
from app.core.rbac import require_roles
from app.core.roles import ADMIN_ROLES
from app.deps import Identity

logger = logging.getLogger(__name__)

router = APIRouter(tags=["admin-datasets"])

# Allowed extensions for upload → staging. Lower-cased, leading dot.
_SUPPORTED_EXTS: frozenset[str] = frozenset({".csv", ".parquet", ".pq"})

# Fixed chunk size for streaming the upload to disk. Big enough that the
# overhead per loop iteration is negligible, small enough that a runaway
# upload trips the size cap within ~1 MiB rather than after the whole
# file has been read into memory.
_UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MiB


# ─── Request / response models ───────────────────────────────────────────────


class UploadResponse(BaseModel):
    upload_id: str
    filename: str
    size_bytes: int
    extension: str  # ".csv" / ".parquet" / ".pq"


class InferredColumn(BaseModel):
    name: str
    inferred_type: str  # "numeric" / "integer" / "categorical" / "text"
    duckdb_type: str
    observed_min: Optional[float] = None
    observed_max: Optional[float] = None
    null_count: int
    distinct_count: int
    distinct_values: Optional[list[str]] = None
    suggested_min: Optional[float] = None
    suggested_max: Optional[float] = None


class InferResponse(BaseModel):
    upload_id: str
    row_count: int
    columns: list[InferredColumn]
    sample_rows: list[dict[str, Any]]


class ColumnSpec(BaseModel):
    """Final per-column spec the wizard sends back at register time."""

    name: str = Field(min_length=1)
    type: str = Field(min_length=1)
    configured_min: Optional[float] = None
    configured_max: Optional[float] = None
    default_sensitivity: Optional[float] = None
    forbidden: bool = False
    description: str = ""
    categories: Optional[list[str]] = None


class RegisterRequest(BaseModel):
    """Body for ``POST /v1/admin/datasets`` — the full dataset config."""

    upload_id: str
    dataset_id: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=256)
    description: str = ""
    table_name: str = Field(min_length=1, max_length=128)
    row_count_approx: int = 0
    epsilon_budget_total: float = 10.0
    min_group_size: int = 5
    allowed_aggregations: list[str] = Field(min_length=1)
    columns: list[ColumnSpec] = Field(min_length=1)
    force: bool = False  # opt out of column-set conflict refusal


class RegisterResponse(BaseModel):
    dataset_id: str
    table_name: str
    parquet_path: str
    row_count: int
    audit_event: str  # "dataset_registered" | "dataset_replaced"


# ─── Filesystem helpers ──────────────────────────────────────────────────────


def _staging_dir() -> Path:
    """Return the resolved staging dir, creating it if necessary."""
    p = Path(settings.dataset_upload_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p.resolve()


def _data_dir() -> Path:
    """Return the resolved durable data dir, creating it if necessary."""
    p = Path(settings.dataset_data_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p.resolve()


def _safe_extension(filename: str) -> str:
    """Return the lower-cased extension (with dot), or empty if absent."""
    ext = Path(filename).suffix.lower()
    return ext


def _staging_path_for(upload_id: str) -> Optional[Path]:
    """Return the staging file path matching ``upload_id`` or ``None``.

    Refuses any upload_id with a path separator or non-hex character so
    a hostile caller can't traverse out of the staging dir. The actual
    extension is recovered by globbing — we don't keep a sidecar.
    """
    if not upload_id or any(c in upload_id for c in ("/", "\\", "..")):
        return None
    base = _staging_dir()
    for ext in _SUPPORTED_EXTS:
        candidate = base / f"{upload_id}{ext}"
        if candidate.exists():
            return candidate
    return None


# ─── Error envelopes ─────────────────────────────────────────────────────────


def _error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    request: Request,
    details: Optional[dict] = None,
) -> JSONResponse:
    """Build a structured ``ErrorResponse`` envelope.

    Bypasses :func:`app.main.http_exception_handler` so we can use
    Phase-B-specific error codes (file_too_large, unsupported_format,
    bounds_violation, schema_conflict) instead of the generic ones the
    handler defaults to.
    """
    request_id = getattr(request.state, "request_id", "") or ""
    return JSONResponse(
        status_code=status_code,
        content={
            "error": code,
            "message": message,
            "details": details or {},
            "request_id": request_id,
        },
    )


# ─── Upload route ────────────────────────────────────────────────────────────


@router.post(
    "/admin/datasets/uploads",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_dataset(
    request: Request,
    file: UploadFile = File(...),
    _identity: Identity = Depends(require_roles(*ADMIN_ROLES)),
):
    """Stream an uploaded CSV or Parquet file into the staging dir.

    Aborts and returns 413 ``file_too_large`` if the cumulative byte
    count exceeds ``settings.dataset_upload_max_bytes``. Returns 415
    ``unsupported_format`` for any other extension.
    """
    filename = file.filename or "unnamed"
    ext = _safe_extension(filename)
    if ext not in _SUPPORTED_EXTS:
        return _error_response(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            code="unsupported_format",
            message=(
                f"unsupported file extension '{ext}'. "
                f"supported: {sorted(_SUPPORTED_EXTS)}"
            ),
            request=request,
            details={"extension": ext},
        )

    upload_id = secrets.token_urlsafe(16)
    target = _staging_dir() / f"{upload_id}{ext}"
    max_bytes = int(settings.dataset_upload_max_bytes)
    written = 0
    try:
        with target.open("wb") as out:
            while True:
                chunk = await file.read(_UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    out.close()
                    target.unlink(missing_ok=True)
                    return _error_response(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        code="file_too_large",
                        message=(
                            f"upload exceeded the {max_bytes}-byte limit "
                            f"({written} bytes received before abort)"
                        ),
                        request=request,
                        details={
                            "max_bytes": max_bytes,
                            "received_bytes": written,
                        },
                    )
                out.write(chunk)
    except Exception as exc:
        # Clean up partial file so a retry doesn't see a zombie.
        target.unlink(missing_ok=True)
        logger.exception("upload streaming failed: %s", exc)
        return _error_response(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="upload_failed",
            message=f"failed to stream upload: {exc}",
            request=request,
        )

    return UploadResponse(
        upload_id=upload_id,
        filename=filename,
        size_bytes=written,
        extension=ext,
    )


# ─── Inference route ─────────────────────────────────────────────────────────


def _classify_duckdb_type(duckdb_type: str) -> str:
    """Map a DuckDB type string onto our four-bucket ColumnConfig type.

    DuckDB returns SQL-ish names ("BIGINT", "DOUBLE", "VARCHAR"...). We
    collapse them onto the four buckets the rest of the system already
    understands: ``integer`` / ``numeric`` / ``categorical`` / ``text``.
    The inference step decides between categorical and text based on
    distinct cardinality (see :func:`_infer_columns`).
    """
    t = duckdb_type.upper()
    if any(x in t for x in ("BIGINT", "INT", "HUGEINT", "SMALLINT", "TINYINT")):
        return "integer"
    if any(x in t for x in ("DOUBLE", "FLOAT", "REAL", "DECIMAL", "NUMERIC")):
        return "numeric"
    return "text"  # fallback; categorical is decided downstream


@dataclass
class _ColumnStat:
    name: str
    duckdb_type: str
    observed_min: Optional[float]
    observed_max: Optional[float]
    null_count: int
    distinct_count: int
    distinct_values: Optional[list[str]]


def _read_columns_and_types(
    conn: duckdb.DuckDBPyConnection, source_sql: str, params: list
) -> list[tuple[str, str]]:
    """Return ``[(column_name, duckdb_type), ...]`` for the source.

    Done by executing ``DESCRIBE <source>`` which DuckDB will run end-to-
    end without materialising the file in memory. Each row of the result
    is ``(column_name, column_type, ...)``; we pluck the first two.
    """
    desc = conn.execute(
        f"DESCRIBE SELECT * FROM {source_sql}", params
    ).fetchall()
    return [(row[0], row[1]) for row in desc]


def _suggest_bound(observed: Optional[float], *, low: bool) -> Optional[float]:
    """Pad the observed extreme by 5% so the configured bound has slack.

    Bounds clip; clipping silently is the failure mode that the bounds
    validator exists to prevent. We pad outwards to give the operator
    a default that won't immediately bite if the next batch contains a
    slightly more extreme value. They can always tighten in the wizard.
    """
    if observed is None:
        return None
    delta = abs(observed) * 0.05
    if delta < 1.0:
        delta = 1.0
    return observed - delta if low else observed + delta


def _infer_columns(path: Path) -> tuple[int, list[_ColumnStat], list[dict]]:
    """Run DuckDB introspection and return ``(row_count, stats, samples)``.

    Uses a one-shot in-memory connection — same pattern as
    :mod:`app.core.dataset_bounds` — so the inference path can run
    before the FastAPI lifespan has registered any views and can't leak
    state to query execution.
    """
    ext = path.suffix.lower()
    if ext == ".csv":
        source_sql = "read_csv_auto(?)"
    elif ext in (".parquet", ".pq"):
        source_sql = "read_parquet(?)"
    else:  # defensive — upload route already filters
        raise ValueError(f"unsupported extension: {ext}")
    params = [str(path)]

    conn = duckdb.connect(":memory:")
    try:
        # Total row count.
        total_rows = conn.execute(
            f"SELECT COUNT(*) FROM {source_sql}", params
        ).fetchone()[0]
        total_rows = int(total_rows)

        cols = _read_columns_and_types(conn, source_sql, params)
        cap = int(settings.dataset_inference_distinct_cap)

        stats: list[_ColumnStat] = []
        for name, dtype in cols:
            qn = name.replace('"', '""')
            # Per-column probe. We do four independent SELECTs so
            # min/max can be elided cleanly for non-numeric types
            # rather than hidden behind a CASE WHEN.
            null_count = int(
                conn.execute(
                    f'SELECT SUM(CASE WHEN "{qn}" IS NULL THEN 1 ELSE 0 END) '
                    f"FROM {source_sql}",
                    params,
                ).fetchone()[0]
                or 0
            )
            distinct_count = int(
                conn.execute(
                    f'SELECT COUNT(DISTINCT "{qn}") FROM {source_sql}',
                    params,
                ).fetchone()[0]
                or 0
            )

            obs_min: Optional[float] = None
            obs_max: Optional[float] = None
            if _classify_duckdb_type(dtype) in ("integer", "numeric"):
                row = conn.execute(
                    f'SELECT MIN("{qn}"), MAX("{qn}") FROM {source_sql}',
                    params,
                ).fetchone()
                obs_min = float(row[0]) if row[0] is not None else None
                obs_max = float(row[1]) if row[1] is not None else None

            distinct_values: Optional[list[str]] = None
            if distinct_count > 0 and distinct_count <= cap and _classify_duckdb_type(
                dtype
            ) == "text":
                rows = conn.execute(
                    f'SELECT DISTINCT "{qn}" FROM {source_sql} '
                    f"WHERE \"{qn}\" IS NOT NULL "
                    "ORDER BY 1 LIMIT ?",
                    params + [cap],
                ).fetchall()
                distinct_values = [
                    str(r[0]) for r in rows if r[0] is not None
                ]

            stats.append(
                _ColumnStat(
                    name=name,
                    duckdb_type=dtype,
                    observed_min=obs_min,
                    observed_max=obs_max,
                    null_count=null_count,
                    distinct_count=distinct_count,
                    distinct_values=distinct_values,
                )
            )

        # Sample rows for the preview pane. LIMIT 5 keeps the payload
        # tiny even for wide schemas, and is plenty to spot encoding
        # surprises (BOM, weird quoting) before commit.
        sample_rows_raw = conn.execute(
            f"SELECT * FROM {source_sql} LIMIT 5", params
        ).fetchall()
        col_names = [c[0] for c in cols]
        sample_rows: list[dict[str, Any]] = []
        for row in sample_rows_raw:
            sample_rows.append(
                {
                    col_names[i]: (None if row[i] is None else _to_jsonable(row[i]))
                    for i in range(len(col_names))
                }
            )
    finally:
        conn.close()

    return total_rows, stats, sample_rows


def _to_jsonable(v: Any) -> Any:
    """Coerce DuckDB scalar to a JSON-safe value for the sample preview."""
    # int / float / bool / str pass through; everything else gets stringified.
    if isinstance(v, (int, float, bool, str)):
        return v
    return str(v)


@router.post(
    "/admin/datasets/uploads/{upload_id}/infer",
    response_model=InferResponse,
)
async def infer_dataset_schema(
    upload_id: str,
    request: Request,
    _identity: Identity = Depends(require_roles(*ADMIN_ROLES)),
):
    """Run DuckDB schema inference against a previously-uploaded file."""
    path = _staging_path_for(upload_id)
    if path is None:
        return _error_response(
            status_code=status.HTTP_404_NOT_FOUND,
            code="upload_not_found",
            message=f"no staged upload found for id '{upload_id}'",
            request=request,
        )

    try:
        total_rows, stats, sample_rows = _infer_columns(path)
    except Exception as exc:
        logger.exception("inference failed for %s: %s", path, exc)
        return _error_response(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="inference_failed",
            message=(
                f"DuckDB couldn't read the uploaded file: {exc}. "
                "Check that the file is well-formed and re-upload."
            ),
            request=request,
        )

    cap = int(settings.dataset_inference_distinct_cap)
    inferred: list[InferredColumn] = []
    for s in stats:
        bucket = _classify_duckdb_type(s.duckdb_type)
        # Promote text → categorical when distinct cardinality is small
        # enough to enumerate; the wizard can flip it back.
        if bucket == "text" and s.distinct_values is not None:
            bucket = "categorical"
        sug_min = _suggest_bound(s.observed_min, low=True) if bucket in (
            "integer",
            "numeric",
        ) else None
        sug_max = _suggest_bound(s.observed_max, low=False) if bucket in (
            "integer",
            "numeric",
        ) else None
        inferred.append(
            InferredColumn(
                name=s.name,
                inferred_type=bucket,
                duckdb_type=s.duckdb_type,
                observed_min=s.observed_min,
                observed_max=s.observed_max,
                null_count=s.null_count,
                distinct_count=s.distinct_count,
                distinct_values=(
                    s.distinct_values
                    if (s.distinct_values is not None and s.distinct_count <= cap)
                    else None
                ),
                suggested_min=sug_min,
                suggested_max=sug_max,
            )
        )

    return InferResponse(
        upload_id=upload_id,
        row_count=total_rows,
        columns=inferred,
        sample_rows=sample_rows,
    )


# ─── Register route ──────────────────────────────────────────────────────────


def _convert_csv_to_parquet(src: Path, dst: Path) -> None:
    """COPY (SELECT * FROM read_csv_auto(src)) TO dst (FORMAT PARQUET).

    DuckDB's ``COPY ... TO <path>`` clause requires the destination as
    a literal in the SQL text — it isn't a positional parameter the
    way the source ``read_csv_auto(?)`` is. We interpolate the
    resolved path with single-quote escaping to keep paths-with-quotes
    safe; the source path stays parameterised because that's a
    user-facing input.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    dst_lit = str(dst).replace("'", "''")
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(
            f"COPY (SELECT * FROM read_csv_auto(?)) TO '{dst_lit}' (FORMAT PARQUET)",
            [str(src)],
        )
    finally:
        conn.close()


def _build_dataset_config(body: RegisterRequest, parquet_rel: str) -> DatasetConfig:
    """Translate the wire request into the internal ``DatasetConfig``.

    The wizard's column shape is identical to the CLI's JSON column
    shape (see ``scripts/register_dataset._parse_column``), so we
    reuse the same ``ColumnConfig`` constructor with no extra
    validation here — the next step (validate_bounds / register) will
    surface any inconsistency.
    """
    cols = [
        ColumnConfig(
            name=c.name,
            type=c.type,
            configured_min=c.configured_min,
            configured_max=c.configured_max,
            default_sensitivity=c.default_sensitivity,
            forbidden=c.forbidden,
            description=c.description,
            categories=c.categories,
        )
        for c in body.columns
    ]
    return DatasetConfig(
        dataset_id=body.dataset_id,
        display_name=body.display_name,
        description=body.description,
        parquet_path=parquet_rel,
        table_name=body.table_name,
        row_count_approx=int(body.row_count_approx),
        epsilon_budget_total=float(body.epsilon_budget_total),
        min_group_size=int(body.min_group_size),
        allowed_aggregations=list(body.allowed_aggregations),
        columns=cols,
    )


@router.post(
    "/admin/datasets",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register_uploaded_dataset(
    body: RegisterRequest,
    request: Request,
    identity: Identity = Depends(require_roles(*ADMIN_ROLES)),
):
    """Validate bounds, register, and live-mount the new dataset."""
    src = _staging_path_for(body.upload_id)
    if src is None:
        return _error_response(
            status_code=status.HTTP_404_NOT_FOUND,
            code="upload_not_found",
            message=f"no staged upload found for id '{body.upload_id}'",
            request=request,
        )

    # Promote staging file → durable parquet path.
    final_path = _data_dir() / f"{body.dataset_id}.parquet"
    try:
        if src.suffix.lower() == ".csv":
            _convert_csv_to_parquet(src, final_path)
        else:
            # Already Parquet — just move it into place.
            if final_path.exists():
                final_path.unlink()
            shutil.copy2(src, final_path)
    except Exception as exc:
        logger.exception("dataset materialisation failed: %s", exc)
        return _error_response(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="materialisation_failed",
            message=f"could not materialise final parquet: {exc}",
            request=request,
        )

    # Build the config against the FINAL path so validate_bounds reads
    # the correct file and the persisted parquet_path round-trips on
    # subsequent loads. We store it as repo-relative when possible so
    # the path stays portable across deployments.
    try:
        rel = os.path.relpath(final_path, Path.cwd())
    except ValueError:
        rel = str(final_path)
    cfg = _build_dataset_config(body, rel)

    # Bounds validation runs against the FINAL parquet, mirroring the CLI.
    try:
        report = validate_bounds(cfg, parquet_path=final_path, force=body.force)
    except BoundsViolationError as exc:
        # Tear down the materialised parquet so a retry isn't blocked
        # by a stale file. The wizard can re-submit with `force=true`
        # or with adjusted bounds; either path re-uploads or re-uses
        # the same staging file.
        final_path.unlink(missing_ok=True)
        return _error_response(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="bounds_violation",
            message=str(exc),
            request=request,
            details={"violations": report_violations_safe(exc)},
        )
    except FileNotFoundError as exc:
        final_path.unlink(missing_ok=True)
        return _error_response(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="materialisation_failed",
            message=str(exc),
            request=request,
        )

    # Register through the same code path as the CLI so the audit
    # event and persisted state are byte-equal.
    try:
        outcome = dataset_repository.register(
            cfg,
            force=body.force,
            actor_tenant_id=identity.tenant_id,
            actor_user_id=identity.user_id,
        )
    except dataset_repository.DatasetSchemaConflictError as exc:
        final_path.unlink(missing_ok=True)
        return _error_response(
            status_code=status.HTTP_409_CONFLICT,
            code="schema_conflict",
            message=str(exc),
            request=request,
            details={"diff": exc.diff, "dataset_id": exc.dataset_id},
        )

    # Live-mount the new view so analysts can hit it without restart.
    try:
        register_parquet_view(cfg.table_name, final_path)
    except Exception as exc:
        # Persist the dataset but warn — a backend restart will retry.
        logger.warning(
            "dataset registered but live-mount failed; restart to recover: %s",
            exc,
        )

    return RegisterResponse(
        dataset_id=cfg.dataset_id,
        table_name=cfg.table_name,
        parquet_path=cfg.parquet_path,
        row_count=int(report.total_rows),
        audit_event=outcome.event_type,
    )


def report_violations_safe(exc: BoundsViolationError) -> list[str]:
    """Best-effort extract of violation strings from the raised error.

    ``BoundsViolationError.summary()`` is multi-line text. We split it
    into bullet-friendly lines so the wizard can render each as its
    own row against the offending column.
    """
    text = str(exc)
    lines = [line.strip().lstrip("- ").strip() for line in text.splitlines()]
    return [line for line in lines if line and not line.endswith(":")]
