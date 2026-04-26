"""
Pytest configuration for backend tests.

Tests run against the in-process memory backend so they don't require a
running PostgreSQL instance. `STORAGE_BACKEND=memory` must be set before
`app.config` is imported — hence the top-of-file `os.environ` assignment.

Redis is disabled for tests (``REDIS_URL=""``): the sim cache, attack
detector, and rate limiter then use their in-process fallbacks. This keeps
the suite runnable without Docker and avoids state leaking across runs when
a developer has a local Redis up.

The TestClient context manager runs the FastAPI lifespan, which attempts to
register the DuckDB view. If the parquet file is missing the startup logs a
warning (non-fatal) so tests that don't query DuckDB still pass.
"""
import os

os.environ.setdefault("STORAGE_BACKEND", "memory")
# Tests exercise the dependency injection layer via X-User-Id / X-Tenant-Id
# headers — AUTH_DEV_MODE=true keeps that path while JWT-enforcement tests
# flip the flag explicitly.
os.environ.setdefault("AUTH_DEV_MODE", "true")
# Disable Redis in tests — callers fall back to in-process state, which is
# what the existing suite expects. Individual tests can re-enable via
# monkeypatch + a running local Redis if they need to exercise that path.
os.environ.setdefault("REDIS_URL", "")

import pytest
from fastapi.testclient import TestClient

from app.core import audit_store
from app.core import dataset_repository
from app.core import governance
from app.core import query_cache
from app.core import user_repository
from app.core.attack import detector as attack_detector
from app.core.attack import detector_config as attack_config
from app.core.budget import authoritative
from app.core.budget import ledger
from app.core.budget import shadow_accountant
from app.core.dp_engine import pipeline as dp_pipeline
from app.core import rate_limit
from app.main import app


@pytest.fixture(scope="session")
def client() -> TestClient:
    """Session-scoped TestClient — starts lifespan once for all tests."""
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _reset_stores() -> None:
    """Wipe ledger + audit + rate-limit state between tests so they stay isolated."""
    ledger.reset_for_testing()
    audit_store.reset_for_testing()
    rate_limit.reset_for_testing()
    dataset_repository.reset_for_testing()
    shadow_accountant.reset_for_testing()
    authoritative.reset_for_testing()
    governance.reset_for_testing()
    attack_detector.reset_for_testing()
    attack_config.reset_for_testing()
    query_cache.reset_for_testing()
    user_repository.reset_for_testing()
    # Defensive: clear the DP pipeline's TEST-ONLY RNG seed so a forgotten
    # teardown in one test cannot make the next test's noise predictable.
    dp_pipeline.set_test_rng_seed(None)
    yield
    dp_pipeline.set_test_rng_seed(None)
