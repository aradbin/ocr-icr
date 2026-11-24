# 0013. License policy: allow PSF-2.0; allow weak copyleft in development-only tools

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (approved both amendments 2026-11-24); agent
- **Related:** BUILD_PLAN §1 rule 5; Phase 0 plan §2 item 3 and §5.3; ADRs 0003, 0011

## Context

BUILD_PLAN §1 rule 5 allows Apache-2.0, MIT, BSD, PostgreSQL and OFL by default and requires human
approval for anything else. Two cases came up in Phase 0a:

1. **PSF-2.0**, the permissive license of Python itself, covers `typing_extensions`, a runtime
   dependency of Pydantic and FastAPI, and `distlib`, a development dependency. It imposes no
   source-sharing obligations, but it was not on the list.
2. **Weak copyleft** (MPL-2.0, LGPL, EPL) appears in development tools: `pathspec` (MPL-2.0, needed by
   mypy), `hypothesis` (MPL-2.0). Weak copyleft only requires sharing changes to the licensed files
   themselves, and only when they are distributed.

## Decision

1. **PSF-2.0 joins the default allowlist** for all scopes.
2. **MPL-2.0, LGPL-2.1, LGPL-3.0 and EPL-2.0 are allowed for development and CI tools only**, on two
   conditions: the package is **never shipped** (not in the dependency closure of the product) and
   **never modified**. In anything shipped, these licenses still need case-by-case approval.
3. Strong copyleft (GPL, AGPL, SSPL) and source-available licenses are unchanged: always need approval.

**Enforcement:** `tools/ci/check_licenses.py` now computes the runtime dependency closure of
`runtime_roots` (`ocricr`) from installed package metadata, following markers and extras.
`dev_only_allowed` licenses pass only outside that closure. If a weak-copyleft package becomes a
runtime dependency, CI fails.

## Consequences

- `pathspec` (via mypy) and `distlib`, `typing_extensions` no longer show as pending. mypy stays as the
  type checker (ADR 0003).
- `hypothesis` (MPL-2.0) can be used for property-based tests, as the Phase 0 plan intended.
- **Semgrep CE stays unadopted**: its engine is LGPL-2.1 (now acceptable for CI), but its maintained
  rule sets are under the Semgrep Rules License, which is source-available and not covered by this
  decision. Using it with only our own rules would be allowed; revisit when a data-flow SAST is needed.
- The "never modified" condition is a process rule: vendoring or patching such a package needs approval.
