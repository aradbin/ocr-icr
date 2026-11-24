# License register

Every dependency, model, dataset, font and external tool is recorded here before it is adopted
(BUILD_PLAN §1 rule 5). CI (`tools/ci/check_licenses.py`, ADR 0011) checks every installed Python package
against this register and `licenses/policy.toml`: a package missing from the tables below fails the build.

**Default allowlist:** Apache-2.0, MIT, BSD (2- and 3-clause), PostgreSQL, OFL-1.1 (fonts).
Anything else needs explicit human approval, recorded in the *Approval* column with the date.

**Scope values:** `runtime` (shipped in a product image or installer), `dev` (development and CI only,
never shipped), `build` (needed to build artifacts, not shipped).

**Status values:** `allowed` (license on the default allowlist), `approved YYYY-MM-DD` (human approved),
`pending` (waiting for a human decision; see the linked question), `rejected`.

## Runtime dependencies

| Package | License | Scope | Pulled in by | Status |
|---|---|---|---|---|
| annotated-types | MIT | runtime | pydantic | allowed |
| pydantic | MIT | runtime | direct (ADR 0012) | allowed |
| pydantic_core | MIT | runtime | pydantic | allowed |
| pydantic-settings | MIT | runtime | direct (ADR 0012) | allowed |
| python-dotenv | BSD-3-Clause | runtime | pydantic-settings | allowed |
| typing-inspection | MIT | runtime | pydantic | allowed |
| typing_extensions | PSF-2.0 | runtime | pydantic, pydantic_core | **pending** (ADR 0003: proposal to allow PSF-2.0) |

## Python development and build dependencies

Versions are those locked in `uv.lock`; the register tracks packages, not versions, unless a license
changed between versions.

| Package | License | Scope | Pulled in by | Status |
|---|---|---|---|---|
| ast_serialize | MIT | dev | mypy | allowed |
| cfgv | MIT | dev | pre-commit | allowed |
| click | BSD-3-Clause | dev | import-linter | allowed |
| coverage | Apache-2.0 | dev | direct | allowed |
| distlib | PSF-2.0 | dev | virtualenv ← pre-commit | **pending** (ADR 0003: proposal to allow PSF-2.0) |
| filelock | MIT | dev | virtualenv | allowed |
| grimp | BSD-2-Clause | dev | import-linter | allowed |
| hatchling | MIT | build | build backend | allowed |
| identify | MIT | dev | pre-commit | allowed |
| import-linter | BSD-2-Clause | dev | direct | allowed |
| iniconfig | MIT | dev | pytest | allowed |
| librt | MIT | dev | mypy | allowed |
| markdown-it-py | MIT | dev | rich | allowed |
| mdurl | MIT | dev | markdown-it-py | allowed |
| mypy | MIT | dev | direct | allowed |
| mypy_extensions | MIT | dev | mypy | allowed |
| nodeenv | BSD-3-Clause | dev | pre-commit | allowed |
| packaging | Apache-2.0 OR BSD-2-Clause | dev | pytest | allowed |
| pathspec | MPL-2.0 | dev | mypy | **pending** (Phase 0 plan §2 item 3; ADR 0003) |
| platformdirs | MIT | dev | virtualenv | allowed |
| pluggy | MIT | dev | pytest | allowed |
| pre-commit | MIT | dev | direct | allowed |
| Pygments | BSD-2-Clause | dev | pytest, rich | allowed |
| pytest | MIT | dev | direct | allowed |
| pytest-cov | MIT | dev | direct | allowed |
| python-discovery | MIT | dev | virtualenv | allowed |
| PyYAML | MIT | dev | pre-commit | allowed |
| rich | MIT | dev | import-linter | allowed |
| ruff | MIT | dev | direct | allowed |
| virtualenv | MIT | dev | pre-commit | allowed |

## Tools and CI actions

| Tool | License | Scope | Status |
|---|---|---|---|
| CPython 3.13 | PSF-2.0 | runtime | **pending** (same PSF-2.0 proposal; the interpreter itself is unavoidable) |
| uv | MIT OR Apache-2.0 | dev, build | allowed |
| actions/checkout | MIT | dev (CI) | allowed |
| actions/upload-artifact | MIT | dev (CI) | allowed |
| astral-sh/setup-uv | MIT | dev (CI) | allowed |
| Dependabot (GitHub service) | n/a (hosted service) | dev (CI) | allowed |
| gitleaks 8.30.1 | MIT | dev (CI) | allowed |
| OSV-Scanner 2.7.1 | Apache-2.0 | dev (CI) | allowed |

## Not adopted (license reasons)

| Candidate | License | Reason |
|---|---|---|
| hypothesis | MPL-2.0 | Waiting for Phase 0 plan §2 item 3 |
| Semgrep CE | LGPL-2.1 engine; separate rules license | Waiting for Phase 0 plan §2 item 3 (ADR 0011) |
| trufflehog | AGPL-3.0 | Copyleft; gitleaks chosen (ADR 0011) |
| Renovate (self-hosted) | AGPL-3.0 | Copyleft; Dependabot chosen (ADR 0011) |
| MinIO | AGPL-3.0; community binaries discontinued | BUILD_PLAN §2.2 |
| Redis ≥ 7.4 | RSAL / SSPL / AGPL | BUILD_PLAN §2.2 |
| HashiCorp Vault | BUSL-1.1 (source-available) | Not open source |
| PyMuPDF, Ghostscript | AGPL-3.0 | Copyleft; would need approval |

## Models, datasets and fonts

None yet.
