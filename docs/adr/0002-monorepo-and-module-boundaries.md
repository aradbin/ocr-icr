# 0002. One monorepo; module boundaries enforced by import contracts

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval); agent
- **Related:** BUILD_PLAN §2.1, `docs/plans/phase-0.md` §3

## Context

BUILD_PLAN §2.1 fixes a modular monolith with strict internal boundaries (ingestion, pipeline,
recognition, validation, review, export, admin, ml) that must be clean enough to split into services
later. Boundaries that are only conventions erode quickly, especially with many contributors.

## Options

1. **One Python package with a subpackage per module; boundaries enforced by import-linter
   contracts in CI.** Cheap; a single version and release; violations fail CI.
2. **One installable package per module** (separate `pyproject.toml` each, workspace dependencies).
   Boundaries enforced by dependency declarations. More packaging overhead per module; cross-module
   refactoring is slower; circular needs show up as packaging errors rather than clear messages.
3. Conventions and code review only. No mechanical enforcement.

## Evidence

- import-linter (BSD-2-Clause, maintained) supports layered and independence contracts with wildcard
  ignore rules. Verified on this repo: a planted import of `ocricr.review.queues` from
  `ocricr.pipeline` and of `ocricr.pipeline.api` from `ocricr.core` both fail the check, while an import
  of `ocricr.review.api` from `ocricr.pipeline` passes.
- Option 2 gives the same guarantees at more cost; it remains available if a module is split out.

## Decision

Option 1.

- Repository layout as in `docs/plans/phase-0.md` §3: `backend/` (the `ocricr` package), `tools/`
  (development-only packages such as the synthetic generator and evaluation harness, not shipped in the
  runtime image), `frontend/`, `forms/`, `deploy/`, `docs/`.
- Package tiers: `ocricr.api` and `ocricr.worker` (entry points) → feature modules → `ocricr.core`
  (shared kernel). Lower tiers never import higher tiers.
- A feature module imports another feature module **only through its `api` submodule**.
- `ocricr.core` imports no other `ocricr` module.
- Contracts live in the root `pyproject.toml` under `[tool.importlinter]`; a test checks that the
  contracts list every feature module.
- Adding a top-level module requires an ADR (a test fails otherwise).

## Consequences

- Cross-module calls go through explicit interfaces, which makes later service extraction tractable.
- Some code will need a home in `core` or a module's `api`; `core` must stay small (types, interfaces,
  primitives), not become a dumping ground. Reviewed in each PR.
