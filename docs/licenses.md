# License register

Every dependency, model, dataset, font and external tool is recorded here before it is adopted
(BUILD_PLAN §1 rule 5). CI (`tools/ci/check_licenses.py`, ADR 0011) checks every installed Python package
against this register and `licenses/policy.toml`: a package missing from the tables below fails the build.

**Default allowlist:** Apache-2.0, MIT, BSD (2- and 3-clause), PostgreSQL, OFL-1.1 (fonts), PSF-2.0
(added 2026-11-24, ADR 0013).
**Development and CI tools only** (never shipped, never modified): MPL-2.0, LGPL-2.1, LGPL-3.0, EPL-2.0
(ADR 0013). CI fails if a package under these licenses enters the runtime dependency closure.
**Permissive, approved 2026-11-24 for all scopes** (ADR 0014): MIT-CMU, HPND, Zlib, 0BSD, CC0-1.0,
ISC, libpng, IJG, libtiff, FTL, BSD-3-Clause-Open-MPI, and the GCC Runtime Library Exception
(`GPL-3.0-or-later WITH GCC-exception-3.1`) for the libgfortran bundled in NumPy wheels.
**Approved 2026-11-24 (ADR 0019):** BSL-1.0, Unicode-3.0, AGG 2.3 (`LicenseRef-AGG-2.3`) and Apache-2.0
WITH LLVM-exception for all scopes; CC-BY-4.0 for data and documentation files inside packages;
libquadmath (LGPL-2.1-or-later) as an unmodified GCC runtime library bundled in wheels; the Mozilla CA
bundle (MPL-2.0 data, `certifi` and botocore's `cacert.pem`), never trusted at runtime; base image system
libraries (glibc LGPL-2.1, GCC runtime) in minimal images without GPL userland.
**Approved 2026-11-25 (ADR 0019 addendum):** MIT-0 (MIT No Attribution) for all scopes. Releases must
ship a third-party notices file (Phase 3).
Anything else needs explicit human approval, recorded in the *Status* column with the date.

**Scope values:** `runtime` (shipped in a product image or installer), `dev` (development and CI only,
never shipped), `build` (needed to build artifacts, not shipped).

**Status values:** `allowed` (license on the default allowlist), `dev-only` (weak copyleft in a
development tool, ADR 0013), `approved YYYY-MM-DD` (human approved), `pending` (waiting for a human
decision; see the linked question), `rejected`.

## Runtime dependencies

| Package | License | Scope | Pulled in by | Status |
|---|---|---|---|---|
| alembic | MIT | runtime | direct (migrations, ADR 0020) | allowed |
| annotated-doc | MIT | runtime | fastapi | allowed |
| annotated-types | MIT | runtime | pydantic | allowed |
| anyio | MIT | runtime | starlette | allowed |
| asn1crypto | MIT | runtime | scramp ← pg8000 | allowed |
| boto3 | Apache-2.0 | runtime | direct (S3 storage client, ADR 0004 addendum) | allowed |
| botocore | Apache-2.0; vendors `cacert.pem` (Mozilla CA bundle, MPL-2.0 data, never trusted at runtime) | runtime | boto3 | allowed; CA bundle approved 2026-11-24 (ADR 0019) |
| cffi | MIT-0 (MIT No Attribution, since 2.0) | runtime | cryptography | allowed (MIT-0 approved 2026-11-25, ADR 0019) |
| click | BSD-3-Clause | runtime | uvicorn; also import-linter (dev) | allowed |
| cryptography | Apache-2.0 OR BSD-3-Clause; wheels bundle OpenSSL (Apache-2.0) | runtime | direct (envelope encryption, ADR 0021) | allowed |
| fastapi | MIT | runtime | direct (HTTP API, BUILD_PLAN §2; ADR 0037) | allowed |
| h11 | MIT | runtime | uvicorn | allowed |
| idna | BSD-3-Clause | runtime | anyio | allowed |
| jmespath | MIT | runtime | botocore | allowed |
| joserfc | BSD-3-Clause | runtime | direct (ID-token validation, ADR 0026) | allowed |
| Mako | MIT | runtime | alembic (migration templates) | allowed |
| MarkupSafe | BSD-3-Clause | runtime | Mako | allowed |
| opentelemetry-api | Apache-2.0 | runtime | direct (tracing, ADR 0034); also fastapi | allowed |
| opentelemetry-sdk | Apache-2.0 | runtime | direct (tracing, ADR 0034) | allowed |
| opentelemetry-semantic-conventions | Apache-2.0 | runtime | opentelemetry-sdk | allowed |
| pg8000 | BSD-3-Clause | runtime | direct (PostgreSQL driver, ADR 0020) | allowed |
| prometheus_client | Apache-2.0 AND BSD-2-Clause | runtime | direct (metrics, ADR 0034) | allowed |
| pycparser | BSD-3-Clause | runtime | cffi | allowed |
| pypdfium2 | Apache-2.0 OR BSD-3-Clause; bundles PDFium (BSD-3-Clause) and its libraries (libjpeg-turbo, libpng, zlib, libtiff, OpenJPEG, lcms2, FreeType, HarfBuzz, abseil, highway, simdutf, fast_float, ICU (Unicode-3.0), dragonbox (Apache-2.0 WITH LLVM-exception or BSL-1.0), llvm-libc, AGG 2.3); CC-BY-4.0 data files. No V8/JavaScript in the build | runtime | direct (PDF rasterization, ADR 0023) | allowed (bundled licenses approved 2026-11-24, ADR 0019) |
| pydantic | MIT | runtime | direct (ADR 0012) | allowed |
| python-dateutil | Apache-2.0 OR BSD-3-Clause (2.9; botocore needs < 3.0) | runtime | pg8000, botocore | allowed |
| pydantic_core | MIT | runtime | pydantic | allowed |
| pydantic-settings | MIT | runtime | direct (ADR 0012) | allowed |
| python-dotenv | BSD-3-Clause | runtime | pydantic-settings | allowed |
| PyYAML | MIT | runtime | direct (Form Definitions, ADR 0006) | allowed |
| s3transfer | Apache-2.0 | runtime | boto3 | allowed |
| scramp | MIT-0 (MIT No Attribution) | runtime | pg8000 (SCRAM authentication) | allowed (MIT-0 approved 2026-11-25, ADR 0019) |
| SQLAlchemy | MIT | runtime | direct (database access, ADR 0020) | allowed |
| six | MIT | runtime | python-dateutil | allowed |
| starlette | BSD-3-Clause | runtime | fastapi | allowed |
| typing-inspection | MIT | runtime | pydantic | allowed |
| typing_extensions | PSF-2.0 | runtime | pydantic, pydantic_core | allowed |
| tzdata | Apache-2.0 | runtime | python-dateutil | allowed |
| urllib3 | MIT | runtime | direct (OIDC provider calls, ADR 0026); also botocore | allowed |
| uvicorn | BSD-3-Clause | runtime | direct (ASGI server, ADR 0037) | allowed |
| zxing-cpp | Apache-2.0; self-contained wheel (one extension module, no bundled third-party libraries) | runtime | direct (QR decoding, ADR 0025) | allowed |

## Python development and build dependencies

Versions are those locked in `uv.lock`; the register tracks packages, not versions, unless a license
changed between versions.

| Package | License | Scope | Pulled in by | Status |
|---|---|---|---|---|
| ast_serialize | MIT | dev | mypy | allowed |
| atheris | Apache-2.0 (LICENSE file; metadata empty); bundles libFuzzer (Apache-2.0 WITH LLVM-exception) | dev | direct (coverage-guided fuzzing of the decoder, ADR 0022) | allowed |
| cfgv | MIT | dev | pre-commit | allowed |
| coverage | Apache-2.0 | dev | direct | allowed |
| distlib | PSF-2.0 | dev | virtualenv ← pre-commit | allowed |
| filelock | MIT | dev | virtualenv | allowed |
| grimp | BSD-2-Clause | dev | import-linter | allowed |
| httpcore2 | BSD-3-Clause | dev | httpx2 | allowed |
| httpx2 | BSD-3-Clause | dev | direct (Starlette TestClient) | allowed |
| hypothesis | MPL-2.0 | dev | direct (property-based tests) | dev-only |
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
| pathspec | MPL-2.0 | dev | mypy | dev-only |
| platformdirs | MIT | dev | virtualenv | allowed |
| pluggy | MIT | dev | pytest | allowed |
| pre-commit | MIT | dev | direct | allowed |
| Pygments | BSD-2-Clause | dev | pytest, rich | allowed |
| pypdf | BSD-3-Clause | dev | direct (PDF rasterization comparison and test PDFs, ADR 0023) | allowed |
| numpy | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0; wheels bundle OpenBLAS (BSD-3-Clause), LAPACK (BSD-3-Clause-Open-MPI), libgfortran (GPL-3.0-or-later WITH GCC-exception-3.1) | dev (runtime from Phase 1) | synthgen | allowed (ADR 0014) |
| pillow | MIT-CMU; wheels bundle libjpeg-turbo (IJG, BSD-3-Clause, Zlib), libpng (libpng), zlib, libtiff (libtiff), FreeType (FTL chosen), HarfBuzz (MIT), lcms2 (MIT), OpenJPEG (BSD-2-Clause), libwebp/libavif (BSD), brotli (MIT), zstd (BSD-3-Clause), xz (0BSD), libxcb/libXau (MIT) | dev (runtime from Phase 1) | synthgen | allowed (ADR 0014) |
| pytest | MIT | dev | direct | allowed |
| pytest-cov | MIT | dev | direct | allowed |
| python-discovery | MIT | dev | virtualenv | allowed |
| rich | MIT | dev | import-linter | allowed |
| segno | BSD-3-Clause | dev | synthgen (QR codes on synthetic templates) | allowed |
| sortedcontainers | Apache-2.0 | dev | hypothesis | allowed |
| ruff | MIT | dev | direct | allowed |
| truststore | MIT | dev | httpx2 | allowed |
| types-PyYAML | Apache-2.0 | dev | direct (mypy stubs) | allowed |
| uniseg | MIT | dev | evalharness (Unicode 15.1 grapheme clusters for CER/WER, incl. Bangla conjuncts) | allowed |
| virtualenv | MIT | dev | pre-commit | allowed |

## Tools and CI actions

| Tool | License | Scope | Status |
|---|---|---|---|
| CPython 3.13 | PSF-2.0 | runtime | allowed |
| PostgreSQL 18 (target), 19 (also tested) | PostgreSQL | runtime (database server; CI service containers) | allowed |
| SeaweedFS 4.55 (open-source edition; the separate enterprise edition is not used) | Apache-2.0 | runtime at Tier M/L where the bank has no S3 (ADR 0004); dev (CI test server) | allowed |
| uv | MIT OR Apache-2.0 | dev, build | allowed |
| actions/checkout | MIT | dev (CI) | allowed |
| actions/upload-artifact | MIT | dev (CI) | allowed |
| astral-sh/setup-uv | MIT | dev (CI) | allowed |
| Dependabot (GitHub service) | n/a (hosted service) | dev (CI) | allowed |
| gitleaks 8.30.1 | MIT | dev (CI) | allowed |
| OSV-Scanner 2.7.1 | Apache-2.0 | dev (CI) | allowed |
| Tesseract OCR 5.3.4 (`tesseract-ocr`, Ubuntu 24.04 package) | Apache-2.0 | dev (CI, baseline evaluation only) | allowed |
| Tesseract English model (`tesseract-ocr-eng`, tessdata) | Apache-2.0 | dev (CI, baseline evaluation only) | allowed |
| Leptonica 1.82 (Tesseract dependency) | BSD-2-Clause | dev (CI) | allowed |

## Not adopted (license reasons)

| Candidate | License | Reason |
|---|---|---|
| Semgrep CE rule sets | Semgrep Rules License (source-available) | Not covered by ADR 0013; engine alone would be allowed in CI |
| trufflehog | AGPL-3.0 | Copyleft; gitleaks chosen (ADR 0011) |
| Renovate (self-hosted) | AGPL-3.0 | Copyleft; Dependabot chosen (ADR 0011) |
| MinIO | AGPL-3.0; community binaries discontinued | BUILD_PLAN §2.2 |
| Redis ≥ 7.4 | RSAL / SSPL / AGPL | BUILD_PLAN §2.2 |
| HashiCorp Vault | BUSL-1.1 (source-available) | Not open source |
| PyMuPDF, Ghostscript | AGPL-3.0 | Copyleft; would need approval |

## Fonts

All from github.com/google/fonts, fetched 2026-11-24, unmodified, SIL OFL 1.1 (allowed by default).
Files, roles and SHA-256 hashes: `assets/fonts/FONTS.toml`; each family's `OFL.txt` is next to it.
Used only for rendering synthetic forms (dev scope).

| Family | Role | License | Status |
|---|---|---|---|
| Lato (Regular, Bold) | printed text on the demo form | OFL-1.1 | allowed |
| Architects Daughter, Caveat, Gochi Hand, Indie Flower, Kalam, Nothing You Could Do, Patrick Hand, Reenie Beanie, Shadows Into Light | synthetic Latin handwriting | OFL-1.1 | allowed |
| Atma, Galada | synthetic Bangla handwriting (Bangla written in English-only fields) | OFL-1.1 | allowed |

## Models and datasets

None yet.
