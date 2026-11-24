# Developer shortcuts. CI runs the same commands (.github/workflows/ci.yml).
.PHONY: sync fmt lint types imports test check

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

check: lint types imports test
