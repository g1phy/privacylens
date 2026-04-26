from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Deployment environment marker. Read from the ``ENV`` env var.
    # Production startup guards (see ``app/main.py``) only fire when this is
    # exactly ``"production"`` — local dev / CI / staging are never affected.
    env: str = "development"

    database_url: str = "postgresql://privacylens:privacylens@localhost:5432/privacylens"
    # Empty string disables Redis entirely — callers fall back to in-process state.
    redis_url: str = "redis://localhost:6379"
    jwt_secret: str = "dev-secret-change-in-production"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60 * 24  # 24 hours

    # Storage backend for the ε-ledger and audit log.
    #   "db"     — PostgreSQL (production default)
    #   "memory" — in-process state (tests, lightweight local dev)
    storage_backend: Literal["memory", "db"] = "db"

    # When True, identity falls back to X-User-Id / X-Tenant-Id headers (with
    # "anonymous"/"default" defaults). Must be False in production — every
    # request must carry a valid Bearer JWT.
    auth_dev_mode: bool = False

    # ── Redis-backed shared state ────────────────────────────────────────────
    # Simulation cache TTL (seconds). Cache key is a SHA256 fingerprint over
    # (tenant, user, dataset, sql, epsilon).
    sim_cache_ttl_seconds: int = 600
    # Attack detector rolling window — keep at most N most recent queries
    # per (tenant, user, dataset), and drop entries older than N seconds.
    attack_window_size: int = 20
    attack_window_seconds: int = 3600
    # Fixed-window rate limit on mutating query endpoints. Per (tenant, user).
    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = 120

    # ── DP shadow accounting (Phase 3b) ──────────────────────────────────────
    # When True, every non-simulated query is ALSO accounted through an RDP
    # (Rényi DP) accountant and the difference against sequential composition
    # is logged. The RDP result NEVER affects budget enforcement, API
    # responses, or rejection logic — it is a verification channel only.
    # Safe in production (shadow-only, exception-swallowed). Flip off with
    # ENABLE_RDP_SHADOW=false to silence the logs.
    enable_rdp_shadow: bool = True
    # Target δ used when converting the composed RDP curve to an (ε, δ)
    # pair. 1e-6 is a common default for DP accounting research papers.
    rdp_shadow_target_delta: float = 1e-6

    # ── Authoritative accountant (Phase 3c) ──────────────────────────────────
    # Which accountant is authoritative for budget enforcement:
    #   "sequential" — basic composition (legacy; the default so an
    #                  in-place upgrade preserves existing behavior).
    #   "shadow"     — sequential authoritative + shadow RDP diagnostics.
    #                  Functionally identical to "sequential" for charging;
    #                  only the log stream differs.
    #   "rdp"        — RDP is authoritative. Per-query charge is the
    #                  RDP-composition delta after including this query's
    #                  events; budget exhaustion is decided under the RDP
    #                  total. A failure in RDP computation FAILS CLOSED
    #                  (the query is rejected) — there is no silent
    #                  fallback to sequential.
    # The flag is independent of ``enable_rdp_shadow`` so operators can
    # keep shadow diagnostics on during/after the cutover.
    accountant_mode: Literal["sequential", "shadow", "rdp"] = "sequential"

    # ── Observability ────────────────────────────────────────────────────────
    # Sentry DSN — leave empty to disable exception reporting (default for
    # local dev and tests). When set, unhandled exceptions are captured with
    # request_id / path / method / user / tenant tags attached.
    sentry_dsn: str = ""
    # Short label that shows up on every Sentry event ("dev", "staging",
    # "prod"). Purely informational; does not gate anything.
    sentry_environment: str = "dev"
    # Fraction of transactions to send to Sentry performance. 0.0 disables
    # performance monitoring (only errors are captured).
    sentry_traces_sample_rate: float = 0.0

    # ── Governance / role-based policies (Phase 3f) ──────────────────────────
    # Master toggle. When False the enforcement layer short-circuits to allow
    # (useful for isolating regressions in CI). Defaults to True so any fresh
    # deployment is safe by default.
    governance_enabled: bool = True

    # ── Query result cache (Phase 3i) ────────────────────────────────────────
    # Exact-match noisy-answer cache. A repeat of an identical query inside
    # ``query_cache_ttl_seconds`` returns the SAME noisy bytes and charges
    # ZERO ε. Identity = tenant/user/dataset + canonical SQL + mechanism +
    # ε + δ (see app.core.query_cache.compute_fingerprint). Absent fuzzy
    # matching by design — any drift in the fingerprinted fields misses.
    query_cache_enabled: bool = True
    query_cache_ttl_seconds: int = 3600
    # Redis NX lock around (tenant, user, dataset, fingerprint) — serializes
    # concurrent identical requests so only the first charges budget. The
    # other concurrent callers wait briefly for the winner's cache entry
    # and then re-read it. Both values are bounded so a crashed worker
    # can't hold the lock forever.
    query_cache_lock_ttl_seconds: int = 10
    query_cache_lock_poll_attempts: int = 20
    query_cache_lock_poll_interval_ms: int = 50

    # ── RESERVED-row reaper (Phase 3-stab C4) ────────────────────────────────
    # A worker crash between ``reserve`` and ``commit`` / ``rollback`` leaves
    # budget pinned on an orphan RESERVED transaction. The reaper periodically
    # rolls back RESERVED rows older than ``reservation_reap_max_age_seconds``
    # so that stranded budget returns to the pool. Bounded per sweep on the DB
    # backend (LIMIT 1000) — a large backlog drains across repeated ticks.
    reservation_reap_enabled: bool = True
    reservation_reap_max_age_seconds: int = 600
    reservation_reap_interval_seconds: int = 60

    # ── CORS (Phase 3-stab M5) ───────────────────────────────────────────────
    # Comma-separated origin allowlist (e.g. "https://app.example.com,https://admin.example.com").
    # "*" is accepted for local dev/tests but ``allow_credentials`` is forced
    # to False whenever ``"*"`` is present — the CORS spec forbids credentials
    # with a wildcard. In production always set an explicit list.
    cors_allow_origins: str = "*"

    # ── Admin dataset upload (Phase B) ───────────────────────────────────────
    # Where ``POST /v1/admin/datasets/uploads`` writes staging files. The
    # path is resolved against the backend working directory; the wizard
    # consumes it on the next step (``/uploads/{id}/infer``) and then
    # promotes (CSV → Parquet) or moves the file into ``dataset_data_dir``
    # on register. Staging files are not auto-cleaned in Phase B — the
    # operator is responsible (or runs the pruner on a 24h cadence).
    dataset_upload_dir: str = "data/uploads"
    # Where final, register-time Parquet files live. Same resolution as
    # :class:`DatasetConfig.get_data_path` (DATA_DIR env var wins, then
    # repo-relative). Configured separately so a deployment with a
    # mounted dataset volume can point uploads → staging volume and
    # registered files → durable volume.
    dataset_data_dir: str = "data"
    # Hard cap on a single upload's payload size. Larger files are
    # rejected with 413 ``file_too_large`` before disk fills. 200 MiB
    # is comfortable for the on-disk demo dataset (parquet ≈ 1 MiB)
    # while leaving headroom for a typical onboarding CSV.
    dataset_upload_max_bytes: int = 200 * 1024 * 1024
    # Soft TTL for staging files (seconds). The upload ID returned to
    # the wizard is treated as expired if the file is older than this;
    # cleanup is the operator's responsibility.
    dataset_upload_ttl_seconds: int = 24 * 3600
    # Maximum distinct values returned for a column during inference.
    # Drives both the categorical/text classification heuristic and the
    # size of the wizard preview payload — past this cap the column is
    # surfaced as "text" rather than a categorical with N choices.
    dataset_inference_distinct_cap: int = 1000

    # ── Reporting (Phase 3h) ─────────────────────────────────────────────────
    # Per-report maximum audit rows. A report window that would load more
    # than this many rows is rejected with HTTP 413 rather than silently
    # truncated — silent truncation would misreport budget totals to an
    # auditor. Narrow the window or filter by user/dataset to try again.
    report_row_cap: int = 2000
    # Maximum number of most-recent queries embedded in a privacy report's
    # appendix. Everything before this is summarized in the aggregate
    # sections; the appendix is a sample, not a complete log.
    report_recent_queries_cap: int = 20

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")


settings = Settings()
