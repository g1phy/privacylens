"""
SQLAlchemy ORM models for PostgreSQL tables.

Used by Alembic for migration generation and by the budget/audit modules
(Parts 4 and 7).  Not used in Part 2 endpoints — included here so the
initial migration can be generated from the metadata.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql import func


class Base(DeclarativeBase):
    pass


class User(Base):
    """Demo users for JWT authentication (seeded in Part 8).

    ``role`` is one of ``ADMIN``, ``ANALYST``, ``AUDITOR`` — enforced
    by a CHECK constraint (migration ``0004``) and at the application
    layer via :mod:`app.core.roles` / :mod:`app.core.rbac`.
    """

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('ADMIN', 'ANALYST', 'AUDITOR')",
            name="ck_users_role",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    username: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False, default="ANALYST")
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class EpsilonLedger(Base):
    """Per-user, per-dataset privacy budget ledger with optimistic locking."""

    __tablename__ = "epsilon_ledger"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "dataset_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    dataset_id: Mapped[str] = mapped_column(Text, nullable=False)
    total_budget: Mapped[float] = mapped_column(Numeric(10, 6), nullable=False)
    consumed: Mapped[float] = mapped_column(
        Numeric(10, 6), nullable=False, default=0
    )
    reserved: Mapped[float] = mapped_column(
        Numeric(10, 6), nullable=False, default=0
    )
    composition_method: Mapped[str] = mapped_column(
        Text, nullable=False, default="sequential"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class EpsilonTransaction(Base):
    """Immutable record of every epsilon reservation, commit, and rollback.

    ``accountant_mode`` / ``mechanism_type`` / ``delta_spent`` were added
    in migration ``0005`` for the Phase 3c RDP cutover. Rows written
    before the cutover are backfilled to ``sequential`` / ``laplace`` /
    ``0`` so historical totals remain interpretable.
    """

    __tablename__ = "epsilon_transactions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('RESERVED','COMMITTED','ROLLED_BACK')",
            name="ck_epsilon_transactions_status",
        ),
        CheckConstraint(
            "accountant_mode IN ('sequential','shadow','rdp')",
            name="ck_epsilon_transactions_accountant_mode",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    ledger_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("epsilon_ledger.id", ondelete="RESTRICT"),
        nullable=False,
    )
    query_id: Mapped[str] = mapped_column(Text, nullable=False)
    requested_epsilon: Mapped[float] = mapped_column(Numeric(10, 6), nullable=False)
    effective_epsilon: Mapped[float] = mapped_column(Numeric(10, 6), nullable=False)
    epsilon_spent: Mapped[float] = mapped_column(Numeric(10, 6), nullable=False)
    delta_spent: Mapped[float] = mapped_column(
        Numeric(12, 10), nullable=False, default=0
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    accountant_mode: Mapped[str] = mapped_column(
        Text, nullable=False, default="sequential"
    )
    mechanism_type: Mapped[str] = mapped_column(
        Text, nullable=False, default="laplace"
    )
    from_cache: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )


class AuditLog(Base):
    """Immutable audit log: one entry per completed/failed/rejected query."""

    __tablename__ = "audit_log"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    event_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    timestamp: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    query_id: Mapped[str] = mapped_column(Text, nullable=False)
    dataset_id: Mapped[str] = mapped_column(Text, nullable=False)
    epsilon_spent: Mapped[float] = mapped_column(Numeric(10, 6), nullable=False)
    query_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    attack_flags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    sql_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_: Mapped[dict] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict
    )


class QueryResultRow(Base):
    """Durable store for QueryResultEnvelope payloads, keyed by query_id.

    Used by GET /v1/queries/{id} and by the async query flow to persist the
    'pending' envelope that is later replaced by the final envelope.
    """

    __tablename__ = "query_results"

    query_id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    dataset_id: Mapped[str] = mapped_column(Text, nullable=False)
    envelope: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class QueryResultCacheRow(Base):
    """Durable cache of noisy answers for exact-match query reuse (Phase 3i).

    Lookup key is ``(tenant_id, user_id, dataset_id, fingerprint)``. The
    fingerprint is a SHA256 over a stable canonicalization of the request
    (dataset, SQL, aggregations, filters, grouping, mechanism, ε, δ,
    policy-relevant params) — see :func:`app.core.query_cache.compute_fingerprint`.

    Rows expire at ``expires_at``; readers MUST filter on ``expires_at > now()``
    so a stale row does not leak across the TTL boundary. ``epsilon_spent``
    records what the first execution originally charged and is kept purely
    for operator visibility — cache hits always charge zero.
    """

    __tablename__ = "query_result_cache"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "user_id",
            "dataset_id",
            "fingerprint",
            name="uq_query_result_cache_identity",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    dataset_id: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    envelope: Mapped[dict] = mapped_column(JSONB, nullable=False)
    epsilon_spent: Mapped[float] = mapped_column(
        Numeric(10, 6), nullable=False, default=0
    )
    cached_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )


class Dataset(Base):
    """Registered dataset — replaces the hardcoded in-memory registry.

    ``parquet_path`` is resolved against DATA_DIR / repo-root at load time
    (see :class:`app.core.dataset_registry.DatasetConfig.get_data_path`).
    ``allowed_aggregations`` is a small JSON array of aggregation names
    (``count``, ``sum``, ``mean``, ``histogram``).
    """

    __tablename__ = "datasets"

    dataset_id: Mapped[str] = mapped_column(Text, primary_key=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    parquet_path: Mapped[str] = mapped_column(Text, nullable=False)
    table_name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    row_count_approx: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    epsilon_budget_total: Mapped[float] = mapped_column(
        Numeric(10, 6), nullable=False, default=10.0
    )
    min_group_size: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    allowed_aggregations: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    # Soft-delete column (Phase A dataset onboarding). NULL = live; any
    # timestamp = archived. Archived rows are preserved so historical
    # audit entries that reference the dataset still resolve, but the
    # public ``GET /v1/datasets`` and schema endpoints filter them out.
    archived_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )


class DatasetColumn(Base):
    """Column definition for a registered dataset.

    ``(dataset_id, name)`` is unique; ``position`` preserves the declared
    order so the schema endpoint returns columns deterministically.
    """

    __tablename__ = "dataset_columns"
    __table_args__ = (
        UniqueConstraint("dataset_id", "name", name="uq_dataset_columns_dataset_name"),
        CheckConstraint(
            "type IN ('numeric','integer','categorical','text')",
            name="ck_dataset_columns_type",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    dataset_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("datasets.dataset_id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    configured_min: Mapped[float | None] = mapped_column(Numeric(20, 6), nullable=True)
    configured_max: Mapped[float | None] = mapped_column(Numeric(20, 6), nullable=True)
    default_sensitivity: Mapped[float | None] = mapped_column(
        Numeric(20, 6), nullable=True
    )
    forbidden: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    categories: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ColumnPolicy(Base):
    """Per-role, per-column access policy (Phase 3f).

    One row = "role R accessing column C of dataset D". ``allow=False`` is a
    hard deny that overrides the dataset's column-level ``forbidden`` flag
    only when stricter (deny wins). ``max_epsilon_per_query`` caps the
    effective ε a single query may spend touching this column; NULL means
    no cap beyond the dataset budget.
    """

    __tablename__ = "column_policies"
    __table_args__ = (
        UniqueConstraint(
            "dataset_id", "role", "column_name",
            name="uq_column_policies_dataset_role_column",
        ),
        CheckConstraint(
            "role IN ('ADMIN','ANALYST','AUDITOR')",
            name="ck_column_policies_role",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    dataset_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("datasets.dataset_id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(Text, nullable=False)
    column_name: Mapped[str] = mapped_column(Text, nullable=False)
    allow: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_epsilon_per_query: Mapped[float | None] = mapped_column(
        Numeric(10, 6), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class DatasetAttackConfig(Base):
    """Per-dataset tunables for the attack detector (Phase 3g).

    One row per ``dataset_id``. Absent rows mean "use code-level
    defaults" (see :mod:`app.core.attack.detector_config`). Thresholds
    are bounded by CHECK constraints so an operator cannot accidentally
    seed always-fire values.

    Fields:
      * ``similarity_threshold`` — 0..1. Minimum normalized predicate
        similarity that counts as a cluster match.
      * ``probing_adjacency_threshold`` — cluster size at which an
        averaging flag escalates to a probing flag (repeated
        slice-and-compare).
      * ``critical_escalation_threshold`` — cluster size at which
        severity escalates to ``critical``. Must be ≥
        ``probing_adjacency_threshold``.
      * ``lookback_window`` — max queries retained per window bucket.
      * ``lookback_seconds`` — max age of a retained query.
      * ``cross_user_enabled`` — gate the cross-user correlation check.
      * ``cross_user_severity`` — severity emitted when a cross-user
        correlation is found ('info' | 'warning' | 'critical').
    """

    __tablename__ = "dataset_attack_configs"
    __table_args__ = (
        CheckConstraint(
            "similarity_threshold >= 0 AND similarity_threshold <= 1",
            name="ck_dataset_attack_configs_similarity_range",
        ),
        CheckConstraint(
            "probing_adjacency_threshold >= 1",
            name="ck_dataset_attack_configs_probing_min",
        ),
        CheckConstraint(
            "critical_escalation_threshold >= probing_adjacency_threshold",
            name="ck_dataset_attack_configs_critical_ordering",
        ),
        CheckConstraint(
            "lookback_window >= 1",
            name="ck_dataset_attack_configs_lookback_window_min",
        ),
        CheckConstraint(
            "lookback_seconds >= 1",
            name="ck_dataset_attack_configs_lookback_seconds_min",
        ),
        CheckConstraint(
            "cross_user_severity IN ('info','warning','critical')",
            name="ck_dataset_attack_configs_cross_user_severity",
        ),
    )

    dataset_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("datasets.dataset_id", ondelete="CASCADE"),
        primary_key=True,
    )
    similarity_threshold: Mapped[float] = mapped_column(
        Numeric(4, 3), nullable=False, default=0.75
    )
    probing_adjacency_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3
    )
    critical_escalation_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, default=6
    )
    lookback_window: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20
    )
    lookback_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3600
    )
    cross_user_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    cross_user_severity: Mapped[str] = mapped_column(
        Text, nullable=False, default="warning"
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class RoleDailyQuota(Base):
    """Per-role daily ε spend cap (Phase 3f).

    One row = "caller in role R against dataset D may spend at most
    ``daily_epsilon`` of effective ε in a single UTC day". Absent rows
    mean "no governance-level daily cap" — the dataset's own ε budget
    (enforced by the ledger) remains the sole ceiling. Daily quotas
    are therefore opt-in per (dataset, role).
    """

    __tablename__ = "role_daily_quotas"
    __table_args__ = (
        UniqueConstraint(
            "dataset_id", "role",
            name="uq_role_daily_quotas_dataset_role",
        ),
        CheckConstraint(
            "role IN ('ADMIN','ANALYST','AUDITOR')",
            name="ck_role_daily_quotas_role",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    dataset_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("datasets.dataset_id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(Text, nullable=False)
    daily_epsilon: Mapped[float] = mapped_column(Numeric(10, 6), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
