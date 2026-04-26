"""
Phase B admin dataset upload + inference + register tests.

Exercises the three new endpoints end-to-end with the FastAPI test
client:

    POST /v1/admin/datasets/uploads               (multipart upload)
    POST /v1/admin/datasets/uploads/{id}/infer    (DuckDB inference)
    POST /v1/admin/datasets                       (validate + register)

Each test uses a temp directory for both the staging dir and the
durable data dir so files written by one test never bleed into
another. The DuckDB inference path runs against real CSV/Parquet
fixtures synthesised inline (small ones — these tests must stay fast).

Audit + dataset-list assertions piggyback on the existing in-memory
backend (see conftest.py) so the suite still runs without Postgres.
"""
from __future__ import annotations

import io
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core import audit_store, dataset_repository
from app.core.roles import ROLE_ADMIN, ROLE_ANALYST, ROLE_AUDITOR


def _admin_headers(tenant: str = "acme", user: str = "u-admin") -> dict[str, str]:
    return {
        "X-Role": ROLE_ADMIN,
        "X-User-Id": user,
        "X-Tenant-Id": tenant,
    }


@pytest.fixture(autouse=True)
def _isolated_dataset_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Point upload + data dirs at a per-test tmpdir so files don't leak.

    Returning the tmpdir lets individual tests inspect what landed on
    disk if they care (most don't).
    """
    upload_dir = tmp_path / "uploads"
    data_dir = tmp_path / "data"
    upload_dir.mkdir()
    data_dir.mkdir()
    monkeypatch.setattr(settings, "dataset_upload_dir", str(upload_dir))
    monkeypatch.setattr(settings, "dataset_data_dir", str(data_dir))
    return tmp_path


# ─── Fixture builders ───────────────────────────────────────────────────────


def _csv_bytes() -> bytes:
    """Tiny employees-style CSV used across most upload/infer tests."""
    return (
        "employee_id,department,salary\n"
        "1,Eng,90000\n"
        "2,Eng,110000\n"
        "3,HR,55000\n"
        "4,HR,72000\n"
        "5,Sales,80000\n"
    ).encode("utf-8")


def _parquet_bytes(tmp_path: Path) -> bytes:
    """Build a Parquet file via DuckDB, return its raw bytes for upload.

    DuckDB's COPY ... TO clause needs the destination as a literal in
    the SQL text (it isn't a positional parameter), so we interpolate
    the resolved tmp path. The CSV source is parameterised since
    read_csv_auto accepts a bound argument.
    """
    src = tmp_path / "_seed.csv"
    src.write_bytes(_csv_bytes())
    out = tmp_path / "_seed.parquet"
    out_lit = str(out).replace("'", "''")
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(
            f"COPY (SELECT * FROM read_csv_auto(?)) TO '{out_lit}' (FORMAT PARQUET)",
            [str(src)],
        )
    finally:
        conn.close()
    return out.read_bytes()


def _upload_csv(client: TestClient, *, tenant: str = "acme") -> str:
    """Upload the canonical CSV and return its upload_id."""
    r = client.post(
        "/v1/admin/datasets/uploads",
        headers=_admin_headers(tenant=tenant),
        files={"file": ("employees.csv", _csv_bytes(), "text/csv")},
    )
    assert r.status_code == 201, r.text
    return r.json()["upload_id"]


# ─── Upload route ───────────────────────────────────────────────────────────


def test_upload_csv_returns_201_with_upload_id(client: TestClient) -> None:
    r = client.post(
        "/v1/admin/datasets/uploads",
        headers=_admin_headers(),
        files={"file": ("employees.csv", _csv_bytes(), "text/csv")},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["filename"] == "employees.csv"
    assert body["extension"] == ".csv"
    assert body["size_bytes"] == len(_csv_bytes())
    assert body["upload_id"]


def test_upload_parquet_accepted(
    client: TestClient, tmp_path: Path
) -> None:
    payload = _parquet_bytes(tmp_path)
    r = client.post(
        "/v1/admin/datasets/uploads",
        headers=_admin_headers(),
        files={
            "file": ("employees.parquet", payload, "application/octet-stream")
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["extension"] == ".parquet"
    assert body["size_bytes"] == len(payload)


def test_upload_unsupported_extension_returns_415(client: TestClient) -> None:
    r = client.post(
        "/v1/admin/datasets/uploads",
        headers=_admin_headers(),
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert r.status_code == 415, r.text
    body = r.json()
    assert body["error"] == "unsupported_format"
    assert body["details"]["extension"] == ".txt"


def test_upload_too_large_returns_413(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tighten the limit to 10 bytes so a tiny CSV trips it."""
    monkeypatch.setattr(settings, "dataset_upload_max_bytes", 10)
    r = client.post(
        "/v1/admin/datasets/uploads",
        headers=_admin_headers(),
        files={"file": ("employees.csv", _csv_bytes(), "text/csv")},
    )
    assert r.status_code == 413, r.text
    body = r.json()
    assert body["error"] == "file_too_large"
    assert body["details"]["max_bytes"] == 10


@pytest.mark.parametrize("role", [ROLE_ANALYST, ROLE_AUDITOR])
def test_upload_forbidden_for_non_admins(client: TestClient, role: str) -> None:
    r = client.post(
        "/v1/admin/datasets/uploads",
        headers={"X-Role": role, "X-User-Id": "u", "X-Tenant-Id": "t"},
        files={"file": ("employees.csv", _csv_bytes(), "text/csv")},
    )
    assert r.status_code == 403, r.text


# ─── Inference route ────────────────────────────────────────────────────────


def test_infer_returns_columns_and_row_count(client: TestClient) -> None:
    upload_id = _upload_csv(client)

    r = client.post(
        f"/v1/admin/datasets/uploads/{upload_id}/infer",
        headers=_admin_headers(),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["upload_id"] == upload_id
    assert body["row_count"] == 5

    cols_by_name = {c["name"]: c for c in body["columns"]}
    assert set(cols_by_name) == {"employee_id", "department", "salary"}
    # Numeric columns surface observed bounds + 5%-padded suggestions.
    salary = cols_by_name["salary"]
    assert salary["inferred_type"] in ("numeric", "integer")
    assert salary["observed_min"] == pytest.approx(55000.0)
    assert salary["observed_max"] == pytest.approx(110000.0)
    assert salary["suggested_min"] is not None
    assert salary["suggested_max"] is not None
    assert salary["suggested_min"] < salary["observed_min"]
    assert salary["suggested_max"] > salary["observed_max"]
    # Low-cardinality text → categorical promotion + distinct values.
    department = cols_by_name["department"]
    assert department["inferred_type"] == "categorical"
    assert set(department["distinct_values"] or []) == {"Eng", "HR", "Sales"}
    # Sample rows present.
    assert len(body["sample_rows"]) == 5


def test_infer_unknown_upload_id_returns_404(client: TestClient) -> None:
    r = client.post(
        "/v1/admin/datasets/uploads/no-such-id/infer",
        headers=_admin_headers(),
    )
    assert r.status_code == 404
    body = r.json()
    assert body["error"] == "upload_not_found"


def test_infer_rejects_path_traversal_upload_id(client: TestClient) -> None:
    """An upload_id containing ``..`` must be rejected by the lookup,
    not mistakenly resolved against the staging dir."""
    # Path-segment-safe ``..`` sequence — slashes would change the route.
    r = client.post(
        "/v1/admin/datasets/uploads/foo..bar/infer",
        headers=_admin_headers(),
    )
    assert r.status_code == 404
    assert r.json()["error"] == "upload_not_found"


@pytest.mark.parametrize("role", [ROLE_ANALYST, ROLE_AUDITOR])
def test_infer_forbidden_for_non_admins(client: TestClient, role: str) -> None:
    r = client.post(
        "/v1/admin/datasets/uploads/anything/infer",
        headers={"X-Role": role, "X-User-Id": "u", "X-Tenant-Id": "t"},
    )
    assert r.status_code == 403


# ─── Register route ─────────────────────────────────────────────────────────


def _register_body(upload_id: str, *, salary_max: float = 200_000.0) -> dict:
    return {
        "upload_id": upload_id,
        "dataset_id": "wizard_demo",
        "display_name": "Wizard Demo",
        "description": "uploaded via tests",
        "table_name": "wizard_demo_view",
        "row_count_approx": 5,
        "epsilon_budget_total": 1.0,
        "min_group_size": 1,
        "allowed_aggregations": ["count", "sum"],
        "force": False,
        "columns": [
            {
                "name": "employee_id",
                "type": "integer",
                "configured_min": 0,
                "configured_max": 1000,
                "default_sensitivity": 1000,
                "forbidden": False,
                "description": "",
                "categories": None,
            },
            {
                "name": "department",
                "type": "categorical",
                "configured_min": None,
                "configured_max": None,
                "default_sensitivity": None,
                "forbidden": False,
                "description": "",
                "categories": ["Eng", "HR", "Sales"],
            },
            {
                "name": "salary",
                "type": "numeric",
                "configured_min": 0,
                "configured_max": salary_max,
                "default_sensitivity": salary_max,
                "forbidden": False,
                "description": "",
                "categories": None,
            },
        ],
    }


def test_register_csv_writes_parquet_and_emits_audit(
    client: TestClient, _isolated_dataset_dirs: Path
) -> None:
    upload_id = _upload_csv(client)
    body = _register_body(upload_id)

    r = client.post(
        "/v1/admin/datasets",
        headers=_admin_headers(tenant="acme", user="u-admin"),
        json=body,
    )
    assert r.status_code == 201, r.text
    rb = r.json()
    assert rb["dataset_id"] == "wizard_demo"
    assert rb["table_name"] == "wizard_demo_view"
    assert rb["row_count"] == 5
    assert rb["audit_event"] == "dataset_registered"

    # The CSV got materialised to Parquet on disk.
    final = _isolated_dataset_dirs / "data" / "wizard_demo.parquet"
    assert final.exists()

    # Repository sees it and audit got the dataset_registered event.
    cfg = dataset_repository.get("wizard_demo")
    assert cfg is not None
    assert cfg.dataset_id == "wizard_demo"

    entries, _ = audit_store.get_entries(
        limit=10, tenant_id="acme", user_id="u-admin"
    )
    assert any(e.event_type == "dataset_registered" for e in entries)


def test_registered_dataset_appears_in_listing(
    client: TestClient,
) -> None:
    upload_id = _upload_csv(client)
    r = client.post(
        "/v1/admin/datasets",
        headers=_admin_headers(),
        json=_register_body(upload_id),
    )
    assert r.status_code == 201

    r = client.get(
        "/v1/datasets",
        headers={"X-Role": ROLE_ANALYST, "X-User-Id": "u", "X-Tenant-Id": "acme"},
    )
    assert r.status_code == 200
    ids = {d["dataset_id"] for d in r.json()["datasets"]}
    assert "wizard_demo" in ids


def test_register_bounds_violation_returns_400(client: TestClient) -> None:
    """salary tops out at 110,000 — configured max=50,000 must trip."""
    upload_id = _upload_csv(client)
    body = _register_body(upload_id, salary_max=50_000.0)

    r = client.post(
        "/v1/admin/datasets",
        headers=_admin_headers(),
        json=body,
    )
    assert r.status_code == 400, r.text
    payload = r.json()
    assert payload["error"] == "bounds_violation"


def test_register_unknown_upload_returns_404(client: TestClient) -> None:
    r = client.post(
        "/v1/admin/datasets",
        headers=_admin_headers(),
        json=_register_body("not-a-real-upload"),
    )
    assert r.status_code == 404
    assert r.json()["error"] == "upload_not_found"


def test_register_schema_conflict_without_force_returns_409(
    client: TestClient,
) -> None:
    """Registering a different column set under the same dataset_id → 409."""
    upload_id = _upload_csv(client)
    assert (
        client.post(
            "/v1/admin/datasets",
            headers=_admin_headers(),
            json=_register_body(upload_id),
        ).status_code
        == 201
    )

    # Re-register with a missing column → conflict.
    upload_id_2 = _upload_csv(client)
    body_v2 = _register_body(upload_id_2)
    body_v2["columns"] = [c for c in body_v2["columns"] if c["name"] != "department"]
    r = client.post(
        "/v1/admin/datasets",
        headers=_admin_headers(),
        json=body_v2,
    )
    assert r.status_code == 409, r.text
    payload = r.json()
    assert payload["error"] == "schema_conflict"
    assert "diff" in payload["details"]


def test_register_schema_conflict_with_force_replaces(
    client: TestClient,
) -> None:
    upload_id = _upload_csv(client)
    client.post(
        "/v1/admin/datasets",
        headers=_admin_headers(),
        json=_register_body(upload_id),
    )

    upload_id_2 = _upload_csv(client)
    body_v2 = _register_body(upload_id_2, salary_max=300_000.0)
    body_v2["force"] = True
    r = client.post(
        "/v1/admin/datasets",
        headers=_admin_headers(),
        json=body_v2,
    )
    assert r.status_code == 201, r.text
    assert r.json()["audit_event"] == "dataset_replaced"


@pytest.mark.parametrize("role", [ROLE_ANALYST, ROLE_AUDITOR])
def test_register_forbidden_for_non_admins(client: TestClient, role: str) -> None:
    r = client.post(
        "/v1/admin/datasets",
        headers={"X-Role": role, "X-User-Id": "u", "X-Tenant-Id": "t"},
        json=_register_body("anything"),
    )
    assert r.status_code == 403


# ─── End-to-end happy path ──────────────────────────────────────────────────


def test_full_wizard_round_trip(client: TestClient) -> None:
    """Upload → infer → register, asserting each handoff is wired right."""
    # 1) upload
    upload_resp = client.post(
        "/v1/admin/datasets/uploads",
        headers=_admin_headers(),
        files={"file": ("employees.csv", _csv_bytes(), "text/csv")},
    )
    assert upload_resp.status_code == 201
    upload_id = upload_resp.json()["upload_id"]

    # 2) infer — the wizard uses these defaults to pre-fill the form
    infer_resp = client.post(
        f"/v1/admin/datasets/uploads/{upload_id}/infer",
        headers=_admin_headers(),
    )
    assert infer_resp.status_code == 200
    inferred = infer_resp.json()
    salary = next(c for c in inferred["columns"] if c["name"] == "salary")

    # 3) register — feed the suggested bounds straight back in
    register_body = _register_body(upload_id)
    for col in register_body["columns"]:
        if col["name"] == "salary":
            col["configured_min"] = salary["suggested_min"]
            col["configured_max"] = salary["suggested_max"]
            col["default_sensitivity"] = (
                salary["suggested_max"] - salary["suggested_min"]
            )
    register_resp = client.post(
        "/v1/admin/datasets",
        headers=_admin_headers(),
        json=register_body,
    )
    assert register_resp.status_code == 201, register_resp.text


# ─── Defensive — silence linter for unused buffer helper ───────────────────

_ = io  # keep import for future tests that need a stream-source upload
