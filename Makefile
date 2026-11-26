# Developer shortcuts. CI runs the same commands (.github/workflows/ci.yml).
.PHONY: sync fmt lint types imports test gates scan schemas openapi check migrate migration-sql

sync:
	uv sync --locked --all-groups

fmt:
	uv run --frozen ruff format .
	uv run --frozen ruff check --fix .

lint:
	uv run --frozen ruff format --check .
	uv run --frozen ruff check .

types:
	uv run --frozen mypy

imports:
	uv run --frozen lint-imports

test:
	uv run --frozen pytest --cov

gates:
	uv run --frozen python tools/ci/check_licenses.py
	uv run --frozen python tools/ci/check_media_provenance.py
	uv run --frozen python tools/ci/export_schemas.py --check
	uv run --frozen python tools/ci/export_openapi.py --check

schemas:
	uv run --frozen python tools/ci/export_schemas.py

openapi:
	uv run --frozen python tools/ci/export_openapi.py

scan:
	./scripts/install-ci-tools.sh
	.tools/bin/gitleaks git --no-banner --redact .
	.tools/bin/osv-scanner scan source --lockfile uv.lock

check: lint types imports test gates

# Database (ADR 0020). Connection from OCRICR_DATABASE__* settings; runs as the migration role.
migrate:
	uv run --frozen alembic -c backend/alembic.ini upgrade head

# SQL of all migrations for a bank DBA to review and run (no database connection needed).
migration-sql:
	uv run --frozen alembic -c backend/alembic.ini upgrade head --sql
