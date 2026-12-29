# Developer shortcuts. CI runs the same commands (.github/workflows/ci.yml).
.PHONY: sync fmt lint types imports test gates scan schemas openapi api-types check migrate migration-sql \
	images images-smoke images-sign-test dev-up dev-down demo-bundle \
	node frontend-install frontend frontend-licenses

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
	uv run --frozen python tools/ci/check_vuln_exceptions.py
	uv run --frozen python tools/ci/export_schemas.py --check
	uv run --frozen python tools/ci/export_openapi.py --check
	uv run --frozen python tools/ci/export_api_types.py --check

schemas:
	uv run --frozen python tools/ci/export_schemas.py

openapi:
	uv run --frozen python tools/ci/export_openapi.py

# Frontend API types from the OpenAPI document (ADR 0031); run after `make openapi`.
api-types:
	uv run --frozen python tools/ci/export_api_types.py

scan:
	./scripts/install-ci-tools.sh
	.tools/bin/gitleaks git --no-banner --redact .
	.tools/bin/osv-scanner scan source --lockfile uv.lock --lockfile frontend/pnpm-lock.yaml

check: lint types imports test gates

# Database (ADR 0020). Connection from OCRICR_DATABASE__* settings; runs as the migration role.
migrate:
	uv run --frozen alembic -c backend/alembic.ini upgrade head

# SQL of all migrations for a bank DBA to review and run (no database connection needed).
migration-sql:
	uv run --frozen alembic -c backend/alembic.ini upgrade head --sql

# Frontend (ADR 0031): pinned Node.js and pnpm in .tools/node, then Biome, tsc, Vitest, the
# production build and its CSP check, and the npm license gate.
NODE_PATH_PREFIX := PATH="$(CURDIR)/.tools/node/bin:$$PATH"

node:
	./scripts/install-node.sh

frontend-install: node
	cd frontend && $(NODE_PATH_PREFIX) pnpm install --frozen-lockfile

frontend: frontend-install
	cd frontend && $(NODE_PATH_PREFIX) pnpm run check
	$(MAKE) frontend-licenses

frontend-licenses:
	$(NODE_PATH_PREFIX) uv run --frozen python tools/ci/check_frontend_licenses.py

# Container images (ADR 0033). Behind a TLS-inspecting proxy add
# IMAGE_BUILD_FLAGS="--secret id=build_ca,src=/path/ca.pem --build-arg HTTPS_PROXY".
images:
	for target in app decoder web; do \
	  docker build $(IMAGE_BUILD_FLAGS) -f deploy/images/Dockerfile --target $$target \
	    -t ocricr-$$target:dev . || exit 1; \
	done

images-smoke: images
	deploy/images/smoke.sh ocricr-app:dev ocricr-decoder:dev
	uv run --frozen python deploy/images/smoke_web.py ocricr-web:dev

images-sign-test: images
	deploy/images/sign-test.sh ocricr-app:dev ocricr-decoder:dev ocricr-web:dev

# Development stack (step 18d): Tier S plus Keycloak with synthetic users, seeded through the API.
# OCRICR_DEV_S3=1 uses SeaweedFS as the object store. `make dev-down` keeps the data;
# `deploy/compose/stack.sh dev-down --volumes` wipes it.
dev-up: images
	deploy/compose/stack.sh dev-up $(if $(OCRICR_DEV_S3),--s3)

dev-down:
	deploy/compose/stack.sh dev-down

# Demo kit (docs/plans/demo.md item 6): an offline bundle for one server, in out/demo/.
# Signed models: DEMO_FLAGS="--models DIR --model ID@VERSION --model-key PUBLIC.pem".
demo-bundle: images
	deploy/demo/build.sh --with-docker $(DEMO_FLAGS)
