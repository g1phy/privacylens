"""
SQLAlchemy engine + session factory.

The engine is created lazily the first time it's needed, so importing this
module is safe even when STORAGE_BACKEND=memory (tests, lightweight local dev).

Use `db_session()` as a context manager inside ledger/audit backends. Use
`get_db()` as a FastAPI dependency when a route needs a session directly.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def _normalize_url(url: str) -> str:
    """The sync engine does not understand asyncpg URLs."""
    return url.replace("postgresql+asyncpg://", "postgresql://")


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(
            _normalize_url(settings.database_url),
            pool_pre_ping=True,
            future=True,
        )
    return _engine


def get_sessionmaker() -> sessionmaker[Session]:
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            class_=Session,
            future=True,
        )
    return _SessionLocal


@contextmanager
def db_session() -> Iterator[Session]:
    """Context manager yielding a session; commits on clean exit, rolls back on error."""
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency: yields a session without auto-commit."""
    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.close()


def reset_engine_for_testing() -> None:
    """Drop the cached engine and sessionmaker so they are rebuilt on next use.

    Only meaningful when a test flips STORAGE_BACKEND or DATABASE_URL between
    runs; the default memory backend never touches these at all.
    """
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None
