"""
Idempotent demo-user seed for JWT login in non-dev environments.

Run once after `make migrate` so the frontend / e2e tests can obtain a real
token:

    python scripts/seed_users.py

Creates (or upserts the role of, if already present) one demo user per
role so the frontend / e2e tests can exercise the RBAC paths:

    alice    / alicepw    (tenant: default, role: ANALYST)
    bob      / bobpw      (tenant: acme,    role: ANALYST)
    admin    / adminpw    (tenant: default, role: ADMIN)
    auditor  / auditorpw  (tenant: default, role: AUDITOR)

If a username already exists and its role differs from the spec, the
role is updated in place — this keeps the RBAC demo coherent after
pre-RBAC seeds (alice/bob created as ANALYST) without needing a manual
DB reset. Passwords are never rotated here.

Production deployments must replace these with a real user-provisioning
pipeline.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Allow running as a script from packages/backend/ without `pip install -e .`
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select

from app.core.auth import hash_password
from app.core.db import db_session
from app.core.roles import ROLE_ADMIN, ROLE_ANALYST, ROLE_AUDITOR
from app.models.db import User


DEMO_USERS = [
    {"username": "alice",   "password": "alicepw",   "tenant_id": "default", "role": ROLE_ANALYST},
    {"username": "bob",     "password": "bobpw",     "tenant_id": "acme",    "role": ROLE_ANALYST},
    {"username": "admin",   "password": "adminpw",   "tenant_id": "default", "role": ROLE_ADMIN},
    {"username": "auditor", "password": "auditorpw", "tenant_id": "default", "role": ROLE_AUDITOR},
]


def main() -> None:
    with db_session() as session:
        for spec in DEMO_USERS:
            existing = session.execute(
                select(User).where(User.username == spec["username"])
            ).scalar_one_or_none()
            if existing is not None:
                if existing.role != spec["role"]:
                    existing.role = spec["role"]
                    print(
                        f"~ updated {spec['username']} role → {spec['role']}"
                    )
                else:
                    print(f"· skip {spec['username']} (already exists)")
                continue
            session.add(
                User(
                    username=spec["username"],
                    password_hash=hash_password(spec["password"]),
                    tenant_id=spec["tenant_id"],
                    role=spec["role"],
                )
            )
            print(
                f"+ created {spec['username']} "
                f"(tenant={spec['tenant_id']}, role={spec['role']})"
            )
    print("done.")


if __name__ == "__main__":
    main()
