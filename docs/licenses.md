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
**Approved 2026-11-29 (ADR 0033):** the container base: distroless `cc` (Debian 13) and the standalone
CPython 3.13.14 build, with its statically bundled libraries under bzip2-1.0.6, the SQLite
public-domain dedication (`blessing`) and X11 (ncurses), besides licences already allowed; Debian's
`base-files` and `netbase` (GPL-2 data files, no programs). Berkeley DB 6 (AGPL-3.0, in `_dbm`) and
Tcl/Tk are removed from the build before it ships. `tools/ci/check_image_licenses.py` fails on any
image package outside this review.
**Approved 2026-11-29 (ADR 0033 addendum):** nginx (BSD-2-Clause) with PCRE2 (BSD-3-Clause) and libcrypt
(LGPL-2.1 system library, unmodified) in the web image; the official `postgres:18` image in the Tier S
stack, as an exception to the no-shell rule for that one image.
**Approved 2026-11-29 (ADR 0041):** ClamAV (GPL-2.0) for malware scanning of uploads, as a separate,
unmodified program in its own container (the official `clamav/clamav:*_base` image, Alpine with
BusyBox, approved the same day as a second exception to the no-shell rule), reached only over its
socket protocol and never linked; our client is in-house.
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
| flatbuffers | Apache-2.0 | runtime | onnxruntime | allowed |
| h11 | MIT | runtime | uvicorn | allowed |
| idna | BSD-3-Clause | runtime | anyio | allowed |
| jmespath | MIT | runtime | botocore | allowed |
| joserfc | BSD-3-Clause | runtime | direct (ID-token validation, ADR 0026) | allowed |
| Mako | MIT | runtime | alembic (migration templates) | allowed |
| MarkupSafe | BSD-3-Clause | runtime | Mako | allowed |
| onnxruntime | MIT; the binary contains Eigen (MPL-2.0, unmodified, header-only) and permissive libraries (abseil, protobuf, re2, ONNX, cpuinfo and others, `ThirdPartyNotices.txt`). Pinned below 1.29: later Linux builds contain Microsoft's telemetry client | runtime | direct (model inference, ADR 0045) | approved 2026-12-29 (MPL-2.0 for the unmodified Eigen in the binary, ADR 0045) |
| opentelemetry-api | Apache-2.0 | runtime | direct (tracing, ADR 0034); also fastapi | allowed |
| opentelemetry-sdk | Apache-2.0 | runtime | direct (tracing, ADR 0034) | allowed |
| opentelemetry-semantic-conventions | Apache-2.0 | runtime | opentelemetry-sdk | allowed |
| pg8000 | BSD-3-Clause | runtime | direct (PostgreSQL driver, ADR 0020) | allowed |
| prometheus_client | Apache-2.0 AND BSD-2-Clause | runtime | direct (metrics, ADR 0034) | allowed |
| protobuf | BSD-3-Clause | runtime | onnxruntime | allowed |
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

## Frontend runtime dependencies (npm)

The frontend (ADR 0031) ships as static files. These packages are bundled into them: the closure of
`pnpm licenses list --prod`. `tools/ci/check_frontend_licenses.py` checks every installed npm package
against this register and `licenses/policy.toml`, like the Python gate. Versions are pinned in
`frontend/pnpm-lock.yaml`; pnpm resolves only versions published at least 14 days earlier and runs no
install scripts.

| Package | License | Scope | Pulled in by | Status |
|---|---|---|---|---|
| @babel/runtime | MIT | runtime | @base-ui/react; also dev: @testing-library | allowed |
| @base-ui/react | MIT | runtime | direct (shadcn/ui components, ADR 0046) | allowed |
| @base-ui/utils | MIT | runtime | @base-ui/react | allowed |
| class-variance-authority | Apache-2.0 | runtime | direct | allowed |
| clsx | MIT | runtime | class-variance-authority | allowed |
| cn | MIT | runtime | direct (class names, by shadcn) | allowed |
| cookie-es | MIT | runtime | react-router | allowed |
| csstype | MIT | runtime | @types/react (types only, nothing bundled) | allowed |
| @floating-ui/core | MIT | runtime | @floating-ui/dom | allowed |
| @floating-ui/dom | MIT | runtime | @floating-ui/react-dom | allowed |
| @floating-ui/react-dom | MIT | runtime | @base-ui/react | allowed |
| @floating-ui/utils | MIT | runtime | @base-ui/react | allowed |
| @fontsource-variable/geist | OFL-1.1 | runtime | direct (the Geist font files; see Fonts) | allowed |
| @formatjs/fast-memoize | MIT | runtime | @formatjs/intl, intl-messageformat | allowed |
| @formatjs/icu-messageformat-parser | MIT | runtime | @formatjs/intl, intl-messageformat, … | allowed |
| @formatjs/icu-skeleton-parser | MIT | runtime | @formatjs/icu-messageformat-parser | allowed |
| @formatjs/intl | MIT | runtime | react-intl | allowed |
| intl-messageformat | BSD-3-Clause | runtime | react-intl; also direct (dev: catalogue test) | allowed |
| lucide-react | ISC | runtime | direct (icons) | allowed |
| openapi-fetch | MIT | runtime | direct | allowed |
| openapi-typescript-helpers | MIT | runtime | openapi-fetch | allowed |
| react | MIT | runtime | direct | allowed |
| react-dom | MIT | runtime | direct | allowed |
| react-intl | BSD-3-Clause | runtime | direct | allowed |
| react-router | MIT | runtime | direct | allowed |
| @remix-run/route-pattern | MIT | runtime | react-router | allowed |
| reselect | MIT | runtime | @base-ui/utils | allowed |
| scheduler | MIT | runtime | react-dom | allowed |
| tailwindcss | MIT | runtime | direct (its base styles are in the shipped stylesheet) | allowed |
| @tanstack/query-core | MIT | runtime | @tanstack/react-query | allowed |
| @tanstack/react-query | MIT | runtime | direct | allowed |
| tw-animate-css | MIT | runtime | direct (transitions, in the shipped stylesheet) | allowed |
| @types/react | MIT | runtime | direct (types only, nothing bundled) | allowed |
| use-sync-external-store | MIT | runtime | @base-ui/react | allowed |

Copied source, not a package: the components in `frontend/src/components/ui/` and
`frontend/src/styles/shadcn.css` come from shadcn/ui (`base-nova` style and `shadcn` 4.24.1, MIT, fetched 2026-12-29),
adapted as ADR 0046 says. The licence text ships as `/licenses/shadcn-MIT.txt`.

## Frontend development and build dependencies (npm)

Never shipped: the build (Vite, TypeScript), lint and format (Biome), and tests (Vitest, happy-dom,
Testing Library). lightningcss (MPL-2.0) is Vite's CSS minifier, a build tool used unmodified (ADR 0013).

| Package | License | Scope | Pulled in by | Status |
|---|---|---|---|---|
| ansi-regex | MIT | dev | pretty-format | allowed |
| ansi-styles | MIT | dev | pretty-format | allowed |
| aria-query | Apache-2.0 | dev | @testing-library/dom | allowed |
| assertion-error | MIT | dev | @types/chai | allowed |
| @babel/code-frame | MIT | dev | @testing-library/dom | allowed |
| @babel/helper-validator-identifier | MIT | dev | @babel/code-frame | allowed |
| @biomejs/biome | MIT OR Apache-2.0 | dev | direct (lint and format) | allowed |
| @biomejs/cli-linux-x64 | MIT OR Apache-2.0 | dev | @biomejs/biome | allowed |
| buffer-image-size | MIT | dev | happy-dom | allowed |
| chai | MIT | dev | vitest | allowed |
| Chromium for Playwright (downloaded in CI by `playwright install chromium`; the session's preinstalled build locally) | BSD-3-Clause and the licences of its bundled components | dev (end-to-end test browser; never shipped) | allowed (dev only) |
| dequal | MIT | dev | aria-query | allowed |
| detect-libc | Apache-2.0 | build | lightningcss | allowed |
| dom-accessibility-api | MIT | dev | @testing-library/dom | allowed |
| enhanced-resolve | MIT | build | @tailwindcss/node | allowed |
| entities | BSD-2-Clause | dev | happy-dom | allowed |
| es-module-lexer | MIT | dev | vitest | allowed |
| estree-walker | MIT | dev | @vitest/mocker | allowed |
| expect-type | Apache-2.0 | dev | vitest | allowed |
| fdir | MIT | build | tinyglobby | allowed |
| graceful-fs | ISC | build | enhanced-resolve (pinned to 4.2.11: later versions are BlueOak-1.0.0) | allowed |
| happy-dom | MIT | dev | direct (test DOM) | allowed |
| jiti | MIT | build | @tailwindcss/node | allowed |
| @jridgewell/gen-mapping | MIT | build | @jridgewell/remapping | allowed |
| @jridgewell/remapping | MIT | build | @tailwindcss/node | allowed |
| @jridgewell/resolve-uri | MIT | dev | @jridgewell/trace-mapping | allowed |
| @jridgewell/sourcemap-codec | MIT | dev | @jridgewell/trace-mapping, magic-string | allowed |
| @jridgewell/trace-mapping | MIT | dev | @vitest/mocker | allowed |
| js-tokens | MIT | dev | @babel/code-frame | allowed |
| lightningcss | MPL-2.0 | build | vite | dev-only |
| lightningcss-linux-x64-gnu | MPL-2.0 | build | lightningcss | dev-only |
| lz-string | MIT | dev | @testing-library/dom | allowed |
| magic-string | MIT | dev | @vitest/mocker, vitest | allowed |
| nanoid | MIT | build | postcss | allowed |
| obug | MIT | dev | vitest | allowed |
| @oxc-project/types | MIT | build | rolldown | allowed |
| picocolors | ISC | build | @babel/code-frame, @testing-library/dom, … | allowed |
| picomatch | MIT | build | fdir, tinyglobby, … | allowed |
| playwright | Apache-2.0 | dev | @playwright/test | allowed |
| playwright-core | Apache-2.0 | dev | playwright | allowed |
| @playwright/test | Apache-2.0 | dev | direct (end-to-end test against the development stack, step 19d) | allowed |
| postcss | MIT | build | vite | allowed |
| pretty-format | MIT | dev | @testing-library/dom | allowed |
| react-is | MIT | dev | pretty-format | allowed |
| rolldown | MIT | build | vite | allowed |
| @rolldown/binding-linux-x64-gnu | MIT | build | rolldown | allowed |
| @rolldown/pluginutils | MIT | build | @vitejs/plugin-react, rolldown | allowed |
| source-map-js | BSD-3-Clause | build | postcss | allowed |
| std-env | MIT | dev | vitest | allowed |
| @tailwindcss/node | MIT | build | @tailwindcss/vite | allowed |
| @tailwindcss/oxide | MIT | build | @tailwindcss/vite | allowed |
| @tailwindcss/oxide-linux-x64-gnu | MIT | build | @tailwindcss/oxide | allowed |
| @tailwindcss/oxide-wasm32-wasi | MIT | build | @tailwindcss/oxide | allowed |
| @tailwindcss/vite | MIT | build | direct | allowed |
| tapable | MIT | build | enhanced-resolve | allowed |
| @testing-library/dom | MIT | dev | direct | allowed |
| @testing-library/react | MIT | dev | direct | allowed |
| @testing-library/user-event | MIT | dev | direct | allowed |
| tinybench | MIT | dev | vitest | allowed |
| tinyexec | MIT | dev | vitest | allowed |
| tinyglobby | MIT | build | vite, vitest | allowed |
| @types/aria-query | MIT | dev | @testing-library/dom | allowed |
| @types/chai | MIT | dev | vitest | allowed |
| @types/deep-eql | MIT | dev | @types/chai | allowed |
| @types/estree | MIT | dev | estree-walker | allowed |
| @types/node | MIT | dev | @types/ws, buffer-image-size, … | allowed |
| @types/react-dom | MIT | dev | direct | allowed |
| @types/whatwg-mimetype | MIT | dev | happy-dom | allowed |
| @types/ws | MIT | dev | happy-dom | allowed |
| typescript | Apache-2.0 | build | direct (TypeScript 7, type checking) | allowed |
| @typescript/typescript-linux-x64 | Apache-2.0 | build | typescript | allowed |
| undici-types | MIT | dev | @types/node | allowed |
| vite | MIT | build | direct (build) | allowed |
| @vitejs/plugin-react | MIT | build | direct | allowed |
| vitest | MIT | dev | direct | allowed |
| @vitest/mocker | MIT | dev | vitest | allowed |
| @vitest/spy | MIT | dev | @vitest/mocker | allowed |
| whatwg-mimetype | MIT | dev | happy-dom | allowed |
| why-is-node-running | MIT | dev | vitest | allowed |
| ws | MIT | dev | happy-dom | allowed |

## Tools and CI actions

| Tool | License | Scope | Status |
|---|---|---|---|
| CPython 3.13 | PSF-2.0 | runtime | allowed |
| CPython 3.13.14 standalone build (`python-build-standalone` 20260718, as installed by uv 0.11.32) in the images: PSF-2.0; statically bundles OpenSSL 3.5 (Apache-2.0), libffi (MIT), libedit (BSD-3-Clause; the `readline` module), ncurses 6.5 (X11), SQLite (blessing), xz (0BSD), zlib (Zlib), bzip2 (bzip2-1.0.6), mpdecimal (BSD-2-Clause), expat (MIT), libuuid (BSD-3-Clause), HACL* (MIT OR Apache-2.0). **Removed before shipping:** `_dbm` (Berkeley DB 6.0, AGPL-3.0), `tkinter` with Tcl/Tk and libX11, pip, ensurepip | PSF-2.0 and the bundled licences listed | runtime (app and decoder images) | approved 2026-11-29 (ADR 0033) |
| Distroless `cc-debian13` base image (gcr.io/distroless/cc-debian13:nonroot, digest-pinned): glibc (LGPL-2.1), GCC runtime (GCC exception), OpenSSL 3 (Apache-2.0), zlib, zstd (BSD), CA certificates (MPL-2.0 data), `base-files`/`netbase` (GPL-2 data), tzdata, media-types. No shell, no package manager | as listed | runtime (base of the app and decoder images) | approved 2026-11-29 (ADR 0033) |
| nginx 1.26.3 (Debian 13 package `nginx`, `nginx-common`) with libpcre2-8 10.46 (PCRE2) and libcrypt1 4.4.38 (libxcrypt), copied onto the distroless base; no shell | BSD-2-Clause (nginx); BSD-3-Clause (PCRE2); LGPL-2.1 (libxcrypt, an unmodified, dynamically linked system library) | runtime (web image) | approved 2026-11-29 (ADR 0033 addendum) |
| Debian 13 slim build image (`mirror.gcr.io/library/debian:trixie-slim`, digest-pinned) | Debian userland (GPL and others) | build (web image build stages only; nothing of it ships) | allowed (build only, ADR 0033) |
| uv 0.11.32 container image (`ghcr.io/astral-sh/uv:0.11.32-trixie-slim`, Debian 13 slim) | MIT OR Apache-2.0; Debian userland (GPL) | build (image build stages only; nothing of it ships) | allowed (build only, ADR 0033) |
| PostgreSQL 18 (target), 19 (also tested) | PostgreSQL | runtime (database server; CI service containers) | allowed |
| Official `postgres:18` image (`mirror.gcr.io/library/postgres:18`, digest-pinned in `deploy/compose/compose.yaml`): PostgreSQL with the Debian 13 userland (bash, coreutils and other GPL tools) and `gosu` (Apache-2.0) | PostgreSQL; Debian userland (GPL and others) | runtime (database of the Tier S stack; banks may use their own PostgreSQL 18) | approved 2026-11-29 as the one image with a shell (ADR 0033 addenda); not under the image licence gate; Trivy gate with recorded, expiring exceptions (`deploy/compose/postgres/trivyignore.yaml`, vulnerability policy §6), SBOM archived by CI |
| ClamAV 1.5.5 container image (`clamav/clamav:1.5.5_base`, digest-pinned in `deploy/compose/compose.yaml`): clamd, sigtool and clamdscan on Alpine Linux 3.24 (BusyBox, GPL-2.0; musl, MIT; OpenSSL, Apache-2.0; and other Alpine packages); no signature databases | GPL-2.0 (ClamAV, with bundled libraries under their own licences); Alpine userland (GPL-2.0 and others) | runtime (malware scanning service of the Tier S stack, ADR 0041) | approved 2026-11-29 as a separate, unmodified program, never linked, and as an image with a shell (ADR 0041); not under the image licence gate; Trivy gate (`deploy/compose/clamav/trivyignore.yaml`), SBOM archived by CI |
| ClamAV signature databases (Cisco Talos `main`, `daily`, `bytecode`) | Cisco Talos terms for the official databases | runtime data, **not shipped**: the installation imports them from its own mirror (`stack.sh av-signatures`) | not distributed by us; the bank obtains them under Talos' terms (ADR 0041) |
| SeaweedFS 4.55 (open-source edition; the separate enterprise edition is not used) | Apache-2.0 | runtime at Tier M/L where the bank has no S3 (ADR 0004); dev (CI test server) | allowed |
| SeaweedFS 4.55 container image (`chrislusf/seaweedfs:4.55`, digest-pinned in `deploy/compose/dev-s3.yaml`): SeaweedFS on Alpine Linux (BusyBox, GPL-2.0, and musl, MIT) | Apache-2.0; Alpine userland (GPL-2.0 and others) | dev (development stack and its CI test only; never shipped, never modified) | allowed (dev only, like the Debian build image, ADR 0033) |
| Keycloak 26.8.2 container image (`quay.io/keycloak/keycloak:26.8.2-2`, digest-pinned in `deploy/compose/dev.yaml`): Keycloak on Red Hat UBI 9 micro (RHEL 9 packages under their own open licences; the image under the Red Hat UBI EULA, which permits use and redistribution) | Apache-2.0 (Keycloak); UBI EULA and the packages' licences | dev (development stack and its CI test); shipped unmodified only in the demo kit (`deploy/demo`) | allowed for dev (Phase 1 plan §5.10, §6.2); in the demo kit: approved by the human by merging the demo kit's pull request |
| Docker Engine 29.10.2, its CLI, containerd 2.4.3 (with runc) and Docker Compose 5.8.1: Docker's packages for Ubuntu 24.04, SHA-256-pinned in `deploy/demo/docker-debs.txt` | Apache-2.0 | demo kit (installed on a server that has no Docker; optional) | allowed |
| Ubuntu 24.04 container image (`mirror.gcr.io/library/ubuntu:24.04`, digest-pinned in `deploy/demo/test.Dockerfile`) | Ubuntu packages under their own licences (GPL and others) | dev (the clean machine of the demo kit's test; never shipped) | allowed (dev only, like the Debian build image, ADR 0033) |
| uv | MIT OR Apache-2.0 | dev, build | allowed |
| actions/checkout | MIT | dev (CI) | allowed |
| actions/upload-artifact | MIT | dev (CI) | allowed |
| astral-sh/setup-uv | MIT | dev (CI) | allowed |
| Dependabot (GitHub service) | n/a (hosted service) | dev (CI) | allowed |
| gitleaks 8.30.1 | MIT | dev (CI) | allowed |
| OSV-Scanner 2.7.1 | Apache-2.0 | dev (CI) | allowed |
| Trivy 0.76.2 (container image, digest-pinned) | Apache-2.0 | dev (CI image scanning) | allowed |
| Syft 1.57.2 (container image, digest-pinned) | Apache-2.0 | dev (CI image SBOMs) | allowed |
| cosign 3.1.4 (container image, digest-pinned) | Apache-2.0 | dev (CI signing test); release tooling (ADR 0010) | allowed |
| Distribution registry 2 (`registry:2` via mirror.gcr.io, digest-pinned) | Apache-2.0 | dev (throwaway registry in the signing test) | allowed |
| Node.js 26.13.1 LTS (official Linux x64 build; bundles ICU, OpenSSL, V8 and others under permissive licenses) | MIT | build (frontend build and tests only; the product ships static files) | allowed |
| pnpm 12.20.0 (`@pnpm/exe.linux-x64` native build) | MIT | build | allowed |
| Tesseract OCR 5.3.4 (`tesseract-ocr`, Ubuntu 24.04 package) | Apache-2.0 | dev (CI, baseline evaluation, reading printed labels in `formsetup`) | allowed |
| Tesseract English model (`tesseract-ocr-eng`, tessdata) | Apache-2.0 | dev (CI, baseline evaluation, reading printed labels in `formsetup`) | allowed |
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
| ESLint, typescript-eslint, jsdom (frontend lint and test DOM) | MIT, but they pull in packages under BlueOak-1.0.0 (lru-cache, minimatch) | Human chose Biome and happy-dom instead of approving BlueOak-1.0.0 (2026-11-28, ADR 0031) |
| openapi-typescript, @hey-api/openapi-ts (API type generators) | MIT, but both pull in argparse (Python-2.0) through js-yaml | Human chose an in-house generator (`tools/ci/export_api_types.py`) instead (2026-11-28, ADR 0031) |

## Fonts

All from github.com/google/fonts, fetched 2026-11-24 (Hind Siliguri: 2026-12-29), unmodified, SIL OFL 1.1 (allowed by default).
Files, roles and SHA-256 hashes: `assets/fonts/FONTS.toml`; each family's `OFL.txt` is next to it.
Used only for rendering synthetic forms and instruction sheets (dev scope).

| Family | Role | License | Status |
|---|---|---|---|
| Lato (Regular, Bold) | printed text on the demo form and instruction sheets | OFL-1.1 | allowed |
| Hind Siliguri (Regular) | printed Bangla on instruction sheets | OFL-1.1 | allowed |
| Architects Daughter, Caveat, Gochi Hand, Indie Flower, Kalam, Nothing You Could Do, Patrick Hand, Reenie Beanie, Shadows Into Light | synthetic Latin handwriting | OFL-1.1 | allowed |
| Atma, Galada | synthetic Bangla handwriting (Bangla written in English-only fields) | OFL-1.1 | allowed |

Shipped with the frontend (runtime):

| Family | Role | License | Status |
|---|---|---|---|
| Noto Sans Bengali 3.011 (variable), `frontend/src/fonts/NotoSansBengali.woff2` | Bangla text on the screens (ADR 0031 addendum) | OFL-1.1, no reserved font name; the licence text ships as `/licenses/NotoSansBengali-OFL.txt` | allowed |
| Geist 5.3.1 (variable, Latin), from `@fontsource-variable/geist` | Latin text on the screens (ADR 0046) | OFL-1.1, no reserved font name; the licence text ships as `/licenses/Geist-OFL.txt` | allowed |

From github.com/google/fonts (`ofl/notosansbengali`), fetched 2026-12-29, compressed to WOFF2 with
fonttools and otherwise unmodified. SHA-256 of the source TTF:
`dcd42978094e584a849c84a51450eeac40c8826057d566ea6d4b9627a403a05a`; of the WOFF2:
`c213cda58fe85a19e5327c51768b15431439fff2482d7e25898e69e22e12ba3f`.

## Models and datasets

Never committed: `modelkit fetch` downloads each at a pinned revision and checks its SHA-256
(`tools/modelkit/src/modelkit/sources.py`).

| Model | Source and revision | License | Scope | Status |
|---|---|---|---|---|
| PP-OCRv6_medium_rec (ONNX) | huggingface.co/PaddlePaddle/PP-OCRv6_medium_rec_onnx @ `50c7eac` | Apache-2.0 | benchmark only (ADR 0045) | allowed |
| PP-OCRv6_small_rec (ONNX) | huggingface.co/PaddlePaddle/PP-OCRv6_small_rec_onnx @ `b8f84f0` | Apache-2.0 | runtime (ADR 0045) | allowed |

## Source documents (not in the repository)

Third-party forms used as templates for Form Definitions and for printing blanks in our handwriting
collection (`docs/data/handwriting-collection.md` §3). None is committed or enters a cloud session.
The custodian's forms register, inside the controlled environment, records each form's URL, download
date and the terms of use shown on the publisher's site.

| Source | Terms | Use | Status |
|---|---|---|---|
| Public blank account opening and KYC forms from banks' websites | Published by each bank, which keeps its copyright; no licence granted. Terms per form in the forms register. | Form Definitions and printed blanks in the controlled environment; private demonstrations. Not in published material without the bank's permission. | approved 2026-11-30 (ADR 0042 decision 3) |
| BFIU uniform account opening / KYC profile form ([Circular Letter 01/2017](https://www.bfiu.org.bd/pdf/circular/aml/jan162017bfiul01.pdf)) | Regulatory form issued by BFIU for all scheduled banks; the circular states no reuse terms | As above | pending (circular checked 2026-12-29; reuse terms to confirm) |
| Our handwriting collection (dataset) | Volunteers' consent (`docs/data/collection-consent.md`); not a licence | Golden sets, training and evaluation, within the consent | pending (consent under legal review) |
