# Role-based access control

Phase 2.12 introduced three roles, assigned per-user in the `users`
table and enforced **server-side** on every protected endpoint via a
single FastAPI dependency factory. The UI can hide or disable controls,
but the backend is the source of truth — a hand-crafted HTTP request
with an auditor JWT cannot run a query.

## The three roles

| Role      | Purpose                                                   |
|-----------|-----------------------------------------------------------|
| `ADMIN`   | Register datasets, perform administrative dataset actions |
| `ANALYST` | Run queries / simulate / preview, view own budget & audit |
| `AUDITOR` | Read audit log / query history (scoped to caller)         |

Constants live in [`app/core/roles.py`](../packages/backend/app/core/roles.py).
The `role` column on `users` has a CHECK constraint pinning it to this
set (migration `0004_users_role_check`).

## Access matrix

|                                    | admin | analyst | auditor |
|------------------------------------|:-----:|:-------:|:-------:|
| `GET /v1/datasets`                 |   ✓   |    ✓    |    ✓    |
| `GET /v1/datasets/{id}/schema`     |   ✓   |    ✓    |    ✓    |
| `POST /v1/queries`                 |   ✓   |    ✓    |    ✗    |
| `POST /v1/queries/simulate`        |   ✓   |    ✓    |    ✗    |
| `POST /v1/queries/preview-cohort`  |   ✓   |    ✓    |    ✗    |
| `GET  /v1/audit`                   |   ✓   |    ✓    |    ✓    |
| `GET  /v1/queries/{id}`            |   ✓   |    ✓    |    ✓    |
| `GET  /v1/budget`                  |   ✓   |    ✓    |    ✗    |

Denied requests return HTTP 403 with the project's standard
`ErrorResponse` shape:

```json
{
  "error": "FORBIDDEN",
  "message": "Role 'AUDITOR' is not permitted for this action. Required: ['ADMIN', 'ANALYST'].",
  "details": {},
  "request_id": "…"
}
```

### Why is `GET /v1/audit` open to analysts too?

`GET /v1/audit` scopes results to the caller's `(tenant_id, user_id)`.
An analyst viewing it sees only their own query history — something
analysts already relied on before RBAC was introduced. Cutting them off
would be a UX regression, not a privacy improvement, because an analyst
cannot read another user's audit entries through this endpoint
regardless of role.

### Why is budget closed to auditors?

Budget is current-state operational data, not audit history. An auditor
inspecting activity can see `epsilon_spent` in each audit entry; they
don't need the running-total view, which stays scoped to the user who
owns it.

## How a role is resolved

[`app/deps.py`](../packages/backend/app/deps.py) has two modes:

- **`AUTH_DEV_MODE=false`** (production): role comes from the JWT
  `role` claim. Tokens minted by `POST /v1/auth/login` already include
  it (`app/core/auth.py::create_access_token`). Unknown or missing
  claim → falls back to `ANALYST`, so a stale token never silently
  gains admin access.
- **`AUTH_DEV_MODE=true`** (tests, local dev): role comes from the
  `X-Role` header. Unknown or missing header → `ANALYST`. This
  preserves every pre-RBAC test and curl flow.

In both modes, the normalisation rule is the same: **unknown role ⇒
ANALYST** (the principle of least privilege for the platform's read-ish
default), never `ADMIN`.

## Writing a guarded endpoint

```python
from fastapi import APIRouter, Depends

from app.core.rbac import require_roles
from app.core.roles import QUERY_ROLES
from app.deps import Identity

router = APIRouter()

@router.post("/something")
async def something(
    identity: Identity = Depends(require_roles(*QUERY_ROLES)),
):
    ...
```

For the query endpoints specifically, use `require_query_access`
instead — it composes the role check with the per-minute rate limiter
so both run in a single dependency:

```python
from app.core.rbac import require_query_access

@router.post("/queries")
async def execute_query(
    body: QueryRequest,
    identity: Identity = Depends(require_query_access),
):
    ...
```

Don't roll a one-off check in the handler body. Keeping every policy
decision behind `require_roles` means `FORBIDDEN` is emitted from
exactly one site, and every route's policy is visible next to its
declaration.

## Administrative dataset actions

There is no HTTP endpoint for dataset registration in this phase —
`python -m scripts.register_dataset` runs as a one-off against the
`DATABASE_URL` and is therefore scoped by DB-credential access, which
is effectively admin-only. If a future HTTP admin endpoint is added,
gate it with `require_roles(*ADMIN_ROLES)`.

## Demo users

`scripts/seed_users.py` creates one user per role:

| Username  | Password    | Role    | Tenant  |
|-----------|-------------|---------|---------|
| `alice`   | `alicepw`   | ANALYST | default |
| `bob`     | `bobpw`     | ANALYST | acme    |
| `admin`   | `adminpw`   | ADMIN   | default |
| `auditor` | `auditorpw` | AUDITOR | default |

The seed is idempotent and updates the role in place if it drifts —
safe to re-run after pulling new code. Replace these with a real
provisioning pipeline before production.

## Enforcement tests

The role × endpoint matrix is pinned in
[`tests/test_rbac.py`](../packages/backend/tests/test_rbac.py). Both
the dev-header path and the JWT claim path are covered, so a refactor
that breaks one but not the other will still fail CI.
