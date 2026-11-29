# 0033. Container images: base, Python build, hardening, scanning and signing

- **Status:** Accepted (step 18a). The web image (nginx and the SPA) and the Compose stack follow
  in step 18b.
- **Date:** 2026-11-29
- **Deciders:** human (base image and its licences, 2026-11-29; Phase 1 plan §2 item 3d); agent
- **Related:** Phase 1 plan §5.17, step 18; ADRs 0003, 0010, 0011, 0019, 0022; threat model T02,
  T70–T74

## Context

The plan asks for:

- multi-stage builds on a minimal runtime base without shell or package manager;
- a non-root user and a read-only root filesystem with a tmpfs for `/tmp`;
- separate images for the api and worker, and for the decoder (only Pillow and the PDF library);
- Trivy scans and Syft SBOMs per image, and a cosign signing test with offline verification
  (ADR 0010).

The licence approval of 2026-11-24 (§2 item 3d) allows a minimal base without shell or GPL
userland, with system libraries (glibc, the GCC runtime) accepted. ADR 0003 pins Python 3.13.

## Options and evidence

Each candidate was measured the same way:

- the Python version it ships;
- whether a shell is present;
- which copyleft code it contains, from Syft's package licences and by importing the stdlib
  modules that link external libraries;
- Trivy's counts on 2026-11-29.

| Candidate | Python | Shell | Copyleft inside | Trivy HIGH / MEDIUM | Size |
|---|---|---|---|---|---|
| **A. distroless `cc-debian13` + standalone CPython 3.13.14, pruned** | 3.13.14 (the same build uv uses in development) | none | none that runs: the GCC runtime and glibc are system runtime under §3d; `base-files` and `netbase` are GPL-2 data files | 2 / 36 (both HIGH in the base's `libssl3t64`, no fix released yet) | 164 MB base |
| B. distroless `python3-debian13` | 3.13.5 (Debian's; patch level not ours to choose) | none | GNU readline 8.2 (GPL-3) linked by `readline`; Berkeley DB 5.3 (Sleepycat) linked by `_dbm`; 24 extra Debian packages | 35 / 127 | 91 MB |
| C. Chainguard `python` (free tier) | 3.15 (only `latest` is free: 3.13 cannot be pinned) | none | GNU readline (GPL-3) and gdbm (GPL-3) | not measured (ruled out) | 106 MB |
| D. distroless `python3-debian12` | 3.11 | none | n/a | not measured (ruled out by ADR 0003) | 80 MB |

**A finding in candidate A:** the standalone CPython build statically links **Berkeley DB
6.0.19, which is AGPL-3.0**, into the `_dbm` extension, and Tcl/Tk into `_tkinter`. Neither
is used by the platform. Its `readline` module uses libedit (BSD-3-Clause), not GNU readline.

## Decision

The human chose **A** on 2026-11-29.

### Base and Python

- **Runtime base:** `gcr.io/distroless/cc-debian13:nonroot`, pinned by digest. It provides glibc,
  the GCC runtime, OpenSSL, zlib, zstd, CA certificates and time zones, with no shell and no
  package manager.
- **Python:** the standalone CPython 3.13.14 that uv 0.11.32 installs. uv verifies its download
  against the checksum built into uv.
- **Removed before shipping** (the build fails if any is still importable):
  - `_dbm` (Berkeley DB 6, AGPL-3.0);
  - `_tkinter` with Tcl/Tk, `tkinter`, `idlelib`, `turtledemo`;
  - pip and `ensurepip`;
  - the test suite.
- **Newly approved licences** (bundled statically in that Python): bzip2-1.0.6, SQLite's
  public-domain dedication (`blessing`) and X11 (ncurses). The others in the bundle were already
  allowed (`docs/licenses.md`).

### The images (`deploy/images/Dockerfile`)

- **`app`** (api, worker and `ocricr-admin`): every locked runtime dependency, installed by
  `uv sync --frozen --no-dev`, plus the `ocricr` source.
  - The package is copied in and byte-compiled rather than built as a wheel: a wheel build would
    fetch an unpinned build backend.
  - Migrations and `alembic.ini` are included for the migration role.
  - Entry point `python -m`, command `ocricr.api`; the worker runs `ocricr.worker`.
- **`decoder`:** only the eight locked packages decoding needs (numpy, Pillow, pypdfium2,
  pydantic and its four helpers), installed with `--require-hashes` from the lock, plus the
  `ocricr` source.
  - The build checks that the decoder modules import.
  - Command: `ocricr.ingestion.decoder_service /run/ocricr/decoder/decoder.sock`.
- **Hardening:** both images run as UID 65532 and set `PYTHONSAFEPATH`, `PYTHONUNBUFFERED`, no
  bytecode writing and a UTF-8 locale. Compose (18b) runs them with:
  - a read-only root and a tmpfs `/tmp`;
  - all capabilities dropped and `no-new-privileges`;
  - for the decoder, no network and a PID and memory limit, as ADR 0022 requires.
- **Build behind a TLS-inspecting proxy:** the CA goes in as a BuildKit secret (`build_ca`), and
  proxies as the usual build arguments. Neither ends up in a layer.
- **Build context:** `.dockerignore` excludes everything but the lock, the `pyproject.toml` files,
  the backend source and the migrations. No data, secrets or local environments get in.

### CI (`images` job)

- **Build** both images.
- **Smoke test** (`deploy/images/smoke.sh`):
  - no shell, UID 65532, none of the removed modules;
  - the app's entry points import and its CLI runs on a read-only root;
  - the decoder decodes a synthetic page, refuses a corrupt file and stays healthy, with no
    network, a read-only root, no capabilities and a PID limit.
- **Trivy:** a full report per image (artifact). A **fixable CRITICAL fails the build**;
  unfixable findings are reported, not blocking.
- **Syft:** a CycloneDX SBOM per image (artifact), and `check_image_licenses.py` fails on:
  - any Debian package outside the reviewed base set;
  - any Python package not in `uv.lock` at its locked version;
  - pip or setuptools;
  - any binary but the approved interpreter.
- **Signing test** (`deploy/images/sign-test.sh`, cosign 3.1.4): images are pushed to a throwaway
  local registry and signed with a throwaway key, without the transparency log. They are then
  verified as an offline installation would:
  - an unsigned image and the wrong key are refused;
  - an SBOM blob is signed and verified, and tampering with it is detected.

  **The exact flags** (ADR 0010 asked to pin and test them):
  - **signing:** cosign 3 signs through a signing config by default, so key-based signing
    without the log needs `--use-signing-config=false --tlog-upload=false`;
  - **verifying:** `--insecure-ignore-tlog=true --offline=true`.

  The release key never enters CI.

### Tools

Trivy 0.76.2, Syft 1.57.2, cosign 3.1.4 and the registry run from their official images, pinned
by digest, all Apache-2.0.

## Consequences

- **Updates:** the distroless base and the Python build are updated by changing their pins
  (digest, `PYTHON_VERSION`, uv image), with the gate re-checking every package. The two HIGH
  CVEs in `libssl3t64` disappear with the next base digest that carries the fix. Our Python does
  not use that library: it links its own OpenSSL.
- **Size:** the app image is 454 MB, mostly numpy, Pillow, pypdfium2, boto3 and botocore,
  cryptography and the Python build itself. Stripping debug symbols from the Python build
  (`*_stripped` variants) is a later optimisation.
- **Python updates** follow uv's pinned standalone builds. Each release's bundled-library list is
  re-checked against `docs/licenses.md` when the pin moves.
- **Not covered here:** the web image (nginx with the built SPA), internal TLS and the Compose
  stack are step 18b. The installer's offline verification is Phase 3, using the flags tested here.
