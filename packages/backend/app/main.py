"""
PrivacyLens Engine — FastAPI application entry point.

Startup sequence:
  1. Register each dataset's Parquet file as a DuckDB view.
     Missing files are logged as warnings (not fatal) so the health
     endpoint still responds during initial setup before data is generated.
  2. All API routes are included via sub-routers (one per module).
  3. Start the reservation-reaper background task (Phase 3-stab C4) so
     budget stranded by a worker crash between reserve/commit gets
     returned to the pool on a cadence.
"""
import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

from app.api import admin_datasets as admin_datasets_api
from app.api import admin_users as admin_users_api
from app.api import audit as audit_api
from app.api import auth as auth_api
from app.api import budget as budget_api
from app.api import cohort as cohort_api
from app.api import datasets as datasets_api
from app.api import queries as queries_api
from app.api import reports as reports_api
from app.api import ws as ws_api
from app.config import settings
from app.core import dataset_repository
from app.core import metrics as app_metrics
from app.core import redis_client
from app.core import request_context
from app.core import sentry as sentry_mod
from app.core.budget import ledger as budget_ledger
from app.core.duckdb_conn import register_parquet_view
from app.models.schemas import HealthResponse, WsEventUnion
from app.ws.hub import manager as ws_manager

logger = logging.getLogger(__name__)


# Initialise Sentry before the app starts handling requests. If SENTRY_DSN
# is unset, this is a no-op — local dev and tests stay untouched.
sentry_mod.init_sentry()


# ─── Production startup guards ────────────────────────────────────────────────
#
# A misconfigured prod deployment is the single most dangerous failure mode
# for an auth-bearing system: a server that trusts client-supplied identity
# headers, or one signing tokens with the committed default secret, would
# silently serve forever. We refuse to boot in those cases.
#
# Both guards only fire when ``ENV=production``; local dev, CI, and staging
# are unaffected. Failing here means the process exits non-zero before the
# load balancer ever sees a healthy reply.

_DEFAULT_INSECURE_JWT_SECRET = "dev-secret-change-in-production"
_MIN_JWT_SECRET_BYTES = 32


def _enforce_production_guards() -> None:
    """Refuse to boot when production-incompatible settings are present.

    Raised conditions (each fatal):
      * ``AUTH_DEV_MODE=true`` — would let any caller claim any identity
        via ``X-User-Id`` / ``X-Tenant-Id`` / ``X-Role`` headers.
      * Default or short ``JWT_SECRET`` — tokens would be forgeable from
        public source, or fall below the RFC 7518 §3.2 HS256 minimum.

    Pure function on ``settings`` so tests can drive it directly.
    """
    if settings.env != "production":
        return

    if settings.auth_dev_mode:
        raise RuntimeError(
            "AUTH_DEV_MODE=true is forbidden when ENV=production. "
            "Dev-mode lets clients claim any identity via headers; refusing to boot."
        )

    secret = settings.jwt_secret or ""
    if secret == _DEFAULT_INSECURE_JWT_SECRET:
        raise RuntimeError(
            "JWT_SECRET is set to the shipped default when ENV=production. "
            "Generate a fresh secret (openssl rand -hex 32) and inject via your "
            "secrets manager; refusing to boot."
        )
    if len(secret.encode("utf-8")) < _MIN_JWT_SECRET_BYTES:
        raise RuntimeError(
            f"JWT_SECRET is shorter than {_MIN_JWT_SECRET_BYTES} bytes when "
            "ENV=production (RFC 7518 §3.2 minimum for HS256). Refusing to boot."
        )


_enforce_production_guards()


async def _reservation_reaper() -> None:
    """Phase 3-stab C4: periodically roll back stale RESERVED txns.

    Runs while the app is up. A crash between ``reserve`` and
    ``commit`` / ``rollback`` would otherwise pin budget on an orphan
    reservation forever; this sweep reclaims it. Exceptions are caught
    so a transient DB blip can't kill the background loop.
    """
    interval = max(5, int(settings.reservation_reap_interval_seconds))
    max_age = max(60, int(settings.reservation_reap_max_age_seconds))
    while True:
        try:
            reaped = budget_ledger.reap_stale_reservations(max_age)
            if reaped:
                logger.info(
                    "reservation_reaper: rolled back %d stale RESERVED txns",
                    reaped,
                )
        except Exception as exc:  # pragma: no cover — defensive
            logger.warning("reservation_reaper tick failed: %s", exc)
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    # Load the DB-backed registry (bootstraps the demo dataset on first run
    # if the table is empty) and register a DuckDB view per dataset.
    for dataset_id, cfg in dataset_repository.all().items():
        try:
            path = cfg.get_data_path()
            register_parquet_view(cfg.table_name, path)
        except FileNotFoundError as exc:
            logger.warning(
                "Dataset '%s': data file not found — queries will fail until "
                "you run: python data/generate_demo.py  (%s)",
                dataset_id,
                exc,
            )
    await redis_client.init_redis()
    await ws_manager.start_subscriber()

    reaper_task: asyncio.Task | None = None
    if settings.reservation_reap_enabled:
        reaper_task = asyncio.create_task(
            _reservation_reaper(), name="reservation_reaper"
        )

    try:
        yield
    finally:
        if reaper_task is not None:
            reaper_task.cancel()
            try:
                await reaper_task
            except (asyncio.CancelledError, Exception):
                pass
        await ws_manager.stop_subscriber()
        await redis_client.close_redis()


app = FastAPI(
    title="PrivacyLens Engine",
    version="1.0.0",
    description=(
        "Privacy-preserving analytics API with formal ε-differential privacy "
        "guarantees. Every query passes through sensitivity analysis, Laplace "
        "noise injection, and budget tracking before a result is returned."
    ),
    lifespan=lifespan,
)

# Phase 3-stab M5: explicit CORS allowlist. The legacy default of "*" is
# still accepted so local dev / tests don't break, but credentials are
# disabled whenever the allowlist contains a wildcard — the CORS spec
# forbids sending credentials with Access-Control-Allow-Origin=*, and
# the previous config was technically invalid and silently rejected by
# browsers. Production deployments must set CORS_ALLOW_ORIGINS to a
# comma-separated list of exact origins.
_cors_origins = [
    o.strip() for o in settings.cors_allow_origins.split(",") if o.strip()
]
_cors_allow_credentials = bool(_cors_origins) and "*" not in _cors_origins
if not _cors_origins:
    _cors_origins = ["*"]
    _cors_allow_credentials = False
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Normalise all HTTPExceptions to ErrorResponse shape ─────────────────────

_HTTP_ERROR_CODES = {
    400: "INVALID_QUERY",
    401: "UNAUTHORIZED",
    402: "BUDGET_EXHAUSTED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    422: "INVALID_QUERY",
    429: "RATE_LIMITED",
    500: "SERVER_ERROR",
    501: "NOT_IMPLEMENTED",
}


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    """Attach a per-request id and push safe context into Sentry scope.

    - Sets ``request.state.request_id`` so downstream code can surface it
      in responses and logs.
    - Tags the active Sentry scope with request_id / path / method plus
      X-User-Id / X-Tenant-Id when present. No JWTs or bodies are captured.
    """
    request_id = request.headers.get("X-Request-Id") or str(uuid.uuid4())
    request.state.request_id = request_id
    # Publish request_id via ContextVar so deep call sites (e.g. the DP
    # pipeline / shadow accountant) can read it without threading it.
    request_context.set_request_id(request_id)
    user_id = request.headers.get("X-User-Id")
    tenant_id = request.headers.get("X-Tenant-Id")

    with sentry_mod.request_scope(
        request_id=request_id,
        path=request.url.path,
        method=request.method,
        user_id=user_id,
        tenant_id=tenant_id,
    ):
        response = await call_next(request)

    response.headers["X-Request-Id"] = request_id
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    """Return every HTTP error as an ErrorResponse so the frontend can parse it."""
    if exc.status_code == 402:
        app_metrics.BUDGET_402_TOTAL.inc()
    request_id = getattr(request.state, "request_id", None) or str(uuid.uuid4())
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": _HTTP_ERROR_CODES.get(exc.status_code, "SERVER_ERROR"),
            "message": str(exc.detail),
            "details": {},
            "request_id": request_id,
        },
    )

# ─── Routers ──────────────────────────────────────────────────────────────────

app.include_router(auth_api.router, prefix="/v1")
app.include_router(datasets_api.router, prefix="/v1")
app.include_router(queries_api.router, prefix="/v1")
app.include_router(cohort_api.router, prefix="/v1")
app.include_router(budget_api.router, prefix="/v1")
app.include_router(audit_api.router, prefix="/v1")
app.include_router(reports_api.router, prefix="/v1")
app.include_router(ws_api.router, prefix="/v1")
app.include_router(admin_users_api.router, prefix="/v1")
app.include_router(admin_datasets_api.router, prefix="/v1")

# ─── Health ───────────────────────────────────────────────────────────────────


@app.get("/v1/health", response_model=HealthResponse, tags=["system"])
async def health() -> HealthResponse:
    return HealthResponse(status="ok")


@app.get("/v1/readyz", response_model=HealthResponse, tags=["system"])
async def readyz() -> JSONResponse:
    """Phase 3-stab M2: readiness probe.

    Unlike ``/v1/health`` (cheap liveness), this probe checks the
    dependencies the app needs to serve traffic:
      * PostgreSQL  — only when ``storage_backend=db`` (memory backend
        reports itself ready unconditionally since there is nothing
        external to check).
      * Redis       — only when a URL is configured. Falls back to
        ``ready`` when Redis isn't configured, because the app
        transparently degrades to in-process state in that case.
    A 503 is returned with a ``checks`` map on failure so orchestrators
    can hold traffic until the dependencies come up.
    """
    from app.core.db import get_engine

    checks: dict[str, str] = {}
    ok = True

    if settings.storage_backend == "db":
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception as exc:
            checks["database"] = f"error: {exc}"
            ok = False
    else:
        checks["database"] = "skipped (storage_backend=memory)"

    if settings.redis_url:
        try:
            client = redis_client.get_client()
            if client is None:
                # Client isn't live yet — not fatal; the app degrades.
                checks["redis"] = "unavailable (fallback: in-process)"
            else:
                await client.ping()
                checks["redis"] = "ok"
        except Exception as exc:
            checks["redis"] = f"error: {exc}"
            # Redis is degraded — the app still works with in-process
            # state, so we don't fail readyz solely on Redis.
    else:
        checks["redis"] = "skipped (REDIS_URL empty)"

    status_code = 200 if ok else 503
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ok" if ok else "degraded",
            "checks": checks,
        },
    )


# ─── Prometheus /metrics ──────────────────────────────────────────────────────


@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    """Prometheus scrape endpoint — text exposition format."""
    payload = generate_latest(app_metrics.REGISTRY)
    return Response(content=payload, media_type=CONTENT_TYPE_LATEST)


# ─── WebSocket schema stub (OpenAPI type generation only) ─────────────────────


@app.get(
    "/v1/ws-schema",
    response_model=WsEventUnion,
    include_in_schema=True,
    tags=["system"],
)
async def ws_schema_stub() -> WsEventUnion:  # pragma: no cover
    raise HTTPException(status_code=501, detail="WebSocket schema reference only")
