.PHONY: dev stop build test generate-types check-drift seed seed-users generate-data clean \
        test-backend test-frontend test-e2e install install-e2e typecheck-frontend

# ─── Local development ────────────────────────────────────────────────────────

dev:
	docker compose up --build

dev-detached:
	docker compose up --build -d

stop:
	docker compose down

clean:
	docker compose down -v --remove-orphans

# ─── Type generation pipeline ─────────────────────────────────────────────────
# Source of truth: Pydantic schemas.py → openapi.yaml → shared/types.ts

generate-types:
	@echo "→ Generating openapi.yaml from Pydantic schemas..."
	cd packages/backend && python -c "\
import sys; sys.path.insert(0, '.'); \
from app.main import app; \
import json, pathlib; \
spec = app.openapi(); \
pathlib.Path('openapi.yaml').write_text(__import__('json').dumps(spec, indent=2)); \
print('  openapi.yaml written')"
	@echo "→ Generating shared/types.ts from openapi.yaml..."
	npx --yes openapi-typescript packages/backend/openapi.yaml \
		--output packages/shared/types.ts
	@echo "→ Adding named type exports..."
	node scripts/add-named-exports.js
	@echo "✓ Types regenerated"

check-drift:
	@echo "→ Checking for type drift between backend Pydantic schemas and shared/types.ts..."
	$(MAKE) generate-types
	git diff --exit-code packages/shared/types.ts \
		|| (echo "❌ Type drift detected — run make generate-types and commit the updated types" && exit 1)
	@echo "✓ No drift detected"

# ─── Testing ─────────────────────────────────────────────────────────────────

test:
	cd packages/backend && python -m pytest tests/ -v
	cd packages/frontend && npm test

test-backend:
	cd packages/backend && python -m pytest tests/ -v

test-frontend:
	cd packages/frontend && npm test

test-e2e:
	@echo "→ Running Playwright E2E tests (requires docker compose up && make seed)..."
	cd packages/frontend && npx playwright test

test-e2e-ui:
	@echo "→ Opening Playwright UI mode..."
	cd packages/frontend && npx playwright test --ui

# ─── Database / data ──────────────────────────────────────────────────────────

migrate:
	cd packages/backend && alembic upgrade head

generate-data:
	@echo "→ Generating synthetic demo dataset…"
	python data/generate_demo.py
	@echo "✓ data/employees_demo.parquet ready"

seed:
	@echo "→ Seeding demo data and audit history..."
	cd packages/backend && python scripts/seed.py

seed-users:
	@echo "→ Seeding demo JWT users (alice, bob)..."
	cd packages/backend && python scripts/seed_users.py

# ─── Installation ─────────────────────────────────────────────────────────────

install:
	cd packages/backend && pip install -e ".[dev]"
	cd packages/frontend && npm install

install-e2e:
	@echo "→ Installing Playwright browsers..."
	cd packages/frontend && npx playwright install --with-deps
	@echo "✓ Playwright browsers installed"

typecheck-frontend:
	cd packages/frontend && npx tsc --noEmit
