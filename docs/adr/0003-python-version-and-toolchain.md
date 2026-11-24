# 0003. Python 3.13 and the development toolchain

- **Status:** Accepted (pending items resolved by ADR 0013 on 2026-11-24)
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval); agent
- **Related:** BUILD_PLAN §2.2, §1 rule 5; ADR 0002

## Context

BUILD_PLAN §2.2 fixes "Python (current stable 3.x), fully type-hinted", ONNX models, ONNX Runtime with
the OpenVINO execution provider on Intel CPUs, and PyTorch for training. The Python version must have
binary wheels for all of those. We also need a package manager with lockfiles, a linter/formatter, a
type checker and a test runner.

## Options: Python version

| Version | Status (2026-11-24) | Blocking gap |
|---|---|---|
| 3.15 | newest line (uv 0.11.32 offers only a pre-release build) | ONNX Runtime and `onnxruntime-openvino` publish no cp315 wheels |
| 3.14 | stable | `onnxruntime-openvino` (the OpenVINO execution provider) publishes no cp314 wheels |
| 3.13 | stable, supported until 2029-10 | none |

## Evidence

PyPI metadata checked 2026-11-24 (CPython ABI tags of the latest release's wheels):

| Package | Latest | CPython wheels |
|---|---|---|
| onnxruntime | 1.32.0 | 3.11–3.14 |
| onnxruntime-openvino | 1.24.1 | 3.11–3.13 |
| openvino | 2026.4.1 | 3.10–3.14 |
| torch | 2.15.0 | 3.11–3.15 |
| numpy | 2.5.5 | 3.12–3.15 |
| opencv-python-headless | 5.1.0.95 | abi3 (any ≥ 3.7) |

The OpenVINO execution provider for ONNX Runtime is a fixed decision, and its wheels stop at 3.13.

## Decision

**Python 3.13** for the whole workspace (`requires-python = ">=3.13,<3.14"`, `.python-version`).
Revisit when `onnxruntime-openvino` publishes wheels for a newer version; moving up is a lockfile and CI
change.

**Toolchain** (versions pinned in `uv.lock`):

| Concern | Choice | License | Why |
|---|---|---|---|
| Environments, lockfile, workspace | uv | MIT / Apache-2.0 | Fast, reproducible lockfile with hashes, workspace support |
| Lint + format | ruff | MIT | One tool; includes security rules (flake8-bandit `S`) |
| Type checking | mypy `--strict` | MIT | Mature; Pydantic plugin; pure Python install. Alternative pyright (MIT) needs a Node runtime downloaded at first run. |
| Tests | pytest + pytest-cov + coverage | MIT / MIT / Apache-2.0 | Standard |
| Module boundaries | import-linter | BSD-2-Clause | ADR 0002 |
| Git hooks | pre-commit (local hooks only) | MIT | Hooks call the locked tool versions, so no hook repositories are downloaded |
| Build backend | hatchling | MIT | Simple, standards-based |

## Pending approval (resolved 2026-11-24 by ADR 0013: both approved)

Two transitive development dependencies carry licenses outside the BUILD_PLAN default allowlist. They
are development-only (not shipped in any runtime image) and used unmodified:

- `pathspec` (**MPL-2.0**), required by mypy. Covered by open question 3 of the Phase 0 plan
  (weak-copyleft tools). If not approved, switch the type checker to pyright.
- `distlib` and `typing_extensions` (**PSF-2.0**, the permissive license of Python itself), required
  by pre-commit and mypy. `typing_extensions` will also be a *runtime* dependency once Pydantic is added.
  Proposal: add PSF-2.0 to the default allowlist.

Property-based testing with `hypothesis` (MPL-2.0), named in the Phase 0 plan, is **not** adopted until
open question 3 is answered.

## Consequences

- One Python version everywhere; CI and developers use the same locked tool versions.
- Python 3.13 reaches end of life in October 2029; long-term-support releases must move to a newer
  version before then.
