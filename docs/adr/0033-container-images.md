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
- **Trivy:** a full report per image (artifact). A **fixable CRITICAL fails the build**
  (since step 20c, fixable HIGH too: `scripts/trivy-gate.sh`, ADR 0011 addendum); unfixable
  findings are reported, not blocking.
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

## Addendum: the web image (step 18b, 2026-11-29)

### Context

The web image serves the built SPA and proxies `/api/` to the API, with TLS, the strict CSP and
the other security headers, and upload size and timeout limits. The official nginx image ships a
shell and GPL userland, which the base approval (§2 item 3d) excludes.

### Options

Weighed with the human on 2026-11-29:

1. **nginx copied onto the distroless base** (chosen by the human):
   - for: nginx is the plan's choice, and the one bank operations teams and auditors know
     (hardening guides, CIS benchmarks);
   - against: it needs two libraries beyond the base: PCRE2 (BSD-3-Clause) and libcrypt
     (libxcrypt, LGPL-2.1, an unmodified system library like glibc).
2. **Caddy** (Apache-2.0, one static Go binary on distroless static):
   - for: memory-safe, with the simplest licence position;
   - against: it is less familiar to bank teams, and its default automatic internet HTTPS would
     have to be switched off, or it breaks "nothing leaves the premises".

### Decision

- **What ships** (`web` target):
  - nginx 1.26.3 from Debian 13, pinned to an exact Debian version
    (`NGINX_VERSION`; a Debian security update removes the old version, so the build then fails until
    the pin is raised);
  - its `mime.types`, PCRE2 and libcrypt, with their dpkg records and copyright files, so SBOMs
    and the licence gate see them;
  - the SPA, built in the image from the lockfile with the Node and pnpm pinned in
    `scripts/install-node.sh`, and checked by `check-dist.mjs`.

  The Debian build stage is not shipped. `tools/ci/check_image_licenses.py` now accepts exactly
  these four packages and the nginx binary.
- **nginx configuration** (`deploy/web/nginx.conf`):
  - **TLS:** only on 8443, TLS 1.2 or later with forward-secret AEAD ciphers and no session
    tickets. The certificate and key are mounted at `/run/secrets/tls.crt` and `tls.key`.
  - **Runtime:** UID 65532 on a read-only root, with every temporary path, the PID file and the
    caches on the `/tmp` tmpfs.
  - **Hidden version:** the server version is not sent.
  - **Access logs:** they carry no query strings (rule 5).
  - **Uploads:** `client_max_body_size` is the 500 MB hard cap, the API enforcing the tenant's
    lower limit. Bodies stream through to the API (`proxy_request_buffering off`).
  - **`/api/`:** proxied with `X-Forwarded-For` and `X-Forwarded-Proto: https`. The API keeps
    its own headers and nginx adds only HSTS.
  - **SPA:** client routes fall back to `index.html` (`no-cache`); `/assets/` are cached as
    immutable, and a missing asset is 404.
- **Security headers** (`deploy/web/security-headers.conf`): the CSP, `nosniff`,
  `X-Frame-Options: DENY`, `no-referrer`, the two cross-origin policies, a restrictive
  `Permissions-Policy` and HSTS. A frontend test fails unless the CSP there equals
  `CONTENT_SECURITY_POLICY` in `frontend/src/security/csp.ts`.

### The Tier S database (for step 18c)

The human chose on 2026-11-29 to **ship the official `postgres:18` image** in the single-server
stack, as an approved exception to the no-shell rule for that one image:

- PostgreSQL itself is under the PostgreSQL licence;
- the image's Debian userland includes bash and other GPL tools.

The image is pinned by digest and scanned like ours. The licence gate's reviewed set for it is
defined with the stack in 18c. Banks that run their own PostgreSQL 18 point the stack at it
instead.

### Evidence

- **`deploy/images/smoke_web.py`**, run against the built image as production runs it (read-only
  root, tmpfs `/tmp`, all capabilities dropped, a throwaway CA and certificate) with a stub API:
  - no shell, user `65532:65532`;
  - TLS 1.2 or later, verified against the CA (Python 3.13's strict verification);
  - `index.html` with the exact CSP, `nosniff`, `DENY`, `no-referrer`, HSTS and `no-cache`, and
    no server version;
  - a client route served `index.html`;
  - an asset cached as immutable and carrying the CSP; a missing asset 404;
  - `/api/v1/ping?x=1` proxied with its query and `X-Forwarded-Proto: https`, the API's
    `no-store` kept, HSTS added and no SPA CSP;
  - a 2 MB body streamed to the API intact.
- **Image size:** the web image is 47 MB.
- **Trivy:** 2 HIGH (the base's `libssl3t64`, as for the other images) and nothing HIGH in
  nginx. nginx has one MEDIUM with no fix yet.
- **Licence gate:** the web image's 19 packages are all reviewed. Before the approval was
  recorded, the gate flagged exactly the four nginx packages and the binary.

## Addendum: the Tier S stack and internal TLS (step 18c, 2026-11-29)

### Context

Tier S is one server running the whole platform. Plan §5.17 asks for a Compose stack of the
signed images. §5.14 asks for TLS between the services, not only at the edge: on one host the
traffic between containers crosses a bridge network, and other containers there can read it.

### Decision

- **`deploy/compose/compose.yaml`**, the stack (project `ocricr`):
  - `postgres`, the official `postgres:18` image pinned by digest (approved 2026-11-29);
  - `migrate` (Alembic, as the migration role) and `partitions`: one-off jobs, in that order;
  - `decoder`, with `network_mode: none` (ADR 0022), a PID limit and a memory limit;
  - `worker` and `api`;
  - `web`, nginx, the only service with a published port (`OCRICR_HTTPS_PORT`, default 8443).
- **Two networks:**
  - `data` is `internal` (no route out): the database and the services that use it;
  - `front` has fixed addresses for nginx and the API, because the API believes
    `X-Forwarded-For` only from nginx's address.
- **TLS on every hop**, all verified against one internal CA (or the bank's, whose files replace
  ours):
  - browser to nginx;
  - nginx to the API: `proxy_ssl_verify on` against the CA, by the name `api`
    (`deploy/web/api-tls.conf`). The API serves TLS when `api.tls_cert_file` and
    `api.tls_key_file` are set; they are set both or neither;
  - the API and the worker to PostgreSQL: `database.tls = require` with the CA (ADR 0021).
    PostgreSQL has `ssl=on`, TLS 1.2 or later, and `hostssl` lines only with SCRAM.
- **`deploy/compose/init_secrets.py`** writes, once, into `deploy/compose/secrets/` (ignored by
  git, mode 0700, files 0640):
  - the KEK;
  - the three database passwords: superuser, migrator and application;
  - the internal CA and certificates for `postgres`, `api` and `web`, with the extensions that
    Python 3.13's strict verification needs.
  Secrets reach the containers as files under `/run/secrets` (ADR 0021), never as environment
  variables.
- **Hardening of every container:**
  - a read-only root, tmpfs `/tmp`, all capabilities dropped and `no-new-privileges`;
  - the services run as UID 65532. PostgreSQL runs as its image's `postgres` user (999) from the
    start, so the image's `gosu` is never run. Its key is copied to a tmpfs with mode 0600
    before the server starts.
  - The images now create their mount points owned by 65532, so new named volumes start writable.
- **Health probes:** `python -m ocricr.core.probe`, because the images have no shell or curl.
  - It reaches only loopback URLs.
  - For HTTPS it trusts exactly the service's own certificate (`--pin`).
  - The API is healthy once `/readyz` (the database) answers. The worker is healthy once its
    metrics endpoint answers. nginx starts only when the API is healthy.
- **First steps of an installation:**
  - `ocricr-admin tenants create --code --name` creates a tenant and prints its ID. It runs as
    the migration role, because the application role can only read tenants. It appends
    `admin.tenant_created` to the new tenant's audit chain.
  - `tenants list` lists the tenants.
  - `deploy/compose/stack.sh up | tenant | roles | down` wraps the stack and these commands.
- **The `postgres:18` exception, made concrete:**
  - the image is accepted as a whole at the digest pinned in `compose.yaml`. A new digest is a
    reviewed change like any other;
  - the image licence gate does not apply to it, because its Debian userland is the approved
    exception;
  - CI writes its Trivy report and CycloneDX SBOM next to ours, and fails on a fixable CRITICAL
    (since step 20c, or HIGH) as for our images, apart from the recorded exceptions in
    `deploy/compose/postgres/trivyignore.yaml`. Each is scoped and expires (below; the step 20c
    exceptions are listed in `docs/security/vulnerability-policy.md` §6).
  - Banks that run their own PostgreSQL 18 set `OCRICR_POSTGRES_IMAGE` or point the settings at
    their server.

### Evidence

- **`deploy/compose/stack-test.sh`**, in the CI `images` job and run here. It starts the stack
  with fresh secrets and checks:
  - `/nginx-health`, then `/readyz` through nginx, the API and the database, all over TLS and
    verified against the CA;
  - `/api/v1/auth/session` is 401 without a session, and `/` serves the SPA;
  - plain HTTP on the TLS port is refused (400);
  - every application session in `pg_stat_ssl` uses TLS (TLSv1.3 here);
  - every container has a read-only root, all capabilities dropped and none added, and the
    expected user;
  - the decoder has no network, and only `web` publishes a port;
  - a tenant is created and its first role mappings bootstrapped, and a second bootstrap is
    refused;
  - the audit chain holds `admin.tenant_created`, then `admin.roles_bootstrapped`.
- **`backend/tests/core/test_probe.py`:**
  - the probe passes with the pinned certificate;
  - it fails with another certificate, on a status other than 200, and with nothing listening;
  - it refuses non-loopback and non-HTTP URLs.
- **`backend/tests/db/test_tenants.py`:**
  - codes and names are validated, and a duplicate code is refused;
  - the audit event is written in the new tenant's chain;
  - the application role cannot create tenants.

### A CRITICAL finding in the postgres image: a recorded exception

Trivy reports CVE-2025-68121 (Go `crypto/tls`, CRITICAL, fixed in Go 1.24.13) in the image's
`gosu` 1.20, which is built with Go 1.24.6. The current `postgres:18` digest (built 2026-11-24)
still has it.

In our stack `gosu` never runs, because PostgreSQL starts as its own user, and it does no TLS.
The finding is not reachable here, but it stays in the image.

The human weighed three options on 2026-11-29: a recorded exception, a derived image without
`gosu`, or waiting for an upstream rebuild. They chose **a recorded exception**:

- `deploy/compose/postgres/trivyignore.yaml` ignores this CVE only for
  `usr/local/bin/gosu`, with the reasoning above;
- the entry expires on 2027-03-01. After that the finding fails CI again and must be
  re-decided: by then a rebuilt digest should have dropped it;
- any other fixable CRITICAL in the image fails CI.

Checked here with Trivy 0.76.2 on the pinned digest:

- the gate fails without the file;
- it passes with it;
- it fails again with the entry's date moved into the past.

## Addendum: the development stack (step 18d, 2026-11-29)

### Context

Plan §5.17 asks for a development stack, with Keycloak and SeaweedFS as options, started with
`make dev-up` and seeded with the demo form and a synthetic batch. Plan §5.10 puts Keycloak in that
stack for manual testing of sign-in. The step 19 end-to-end test needs the same stack.

### Decision

- **Overlays on the Tier S stack**, not a second stack: the development stack runs the same images,
  networks, internal TLS and hardening as `compose.yaml`.
  - `dev.yaml` adds Keycloak and sets `OCRICR_ENVIRONMENT=dev`, so no MFA is required.
  - `dev-s3.yaml` adds SeaweedFS as the object store, over TLS with the internal CA.
- **Keycloak 26.8.2** (Apache-2.0), digest-pinned. `start-dev` imports `deploy/compose/dev/realm.json`,
  a template in git that holds no secret:
  - nine synthetic users, `operator1` to `auditor1`, at least one per role, and two config admins
    and two supervisors for the four-eyes approvals;
  - six groups mapped to the six roles;
  - a confidential client with PKCE S256 and a `groups` claim in the ID token.
- **One name for Keycloak from the browser and from the API:** `https://keycloak.localhost:8444`.
  - Browsers resolve `*.localhost` to this machine (RFC 6761), and the published port answers there.
  - Inside the stack the same name is a network alias, so the issuer that the API checks is the URL
    the browser was sent to.
  - Keycloak serves TLS with a certificate from the internal CA, and the API verifies it with that
    CA (`oidc.ca_file`).
- **`init_secrets.py --dev`** writes the client secret, one password for the synthetic users, the
  S3 keys and identities, and the Keycloak and SeaweedFS certificates. It fills them into the realm
  in the secrets directory, so no password is in git.
- **`stack.sh dev-up [--s3]`** (`make dev-up`, `OCRICR_DEV_S3=1`):
  - creates the tenant `dev-bank` and bootstraps the six mappings, once;
  - starts the stack;
  - seeds it, once.

  The tenant ID and a seed marker live in `deploy/compose/.dev/` (ignored by git).
  `dev-down --volumes` wipes the data and the markers together.
- **The seed (`dev_seed.py`) goes only through the API**, signing in through Keycloak's login form as
  a browser does: authorization code with PKCE, cookies and the CSRF header.
  1. `config1` submits the demo form, and `config2` approves it (maker-checker);
  2. `operator1` uploads `synthgen` forms as multi-page TIFFs and submits the batch;
  3. the seed fails unless every file is decoded.

  There is no back door into the database, so seeding exercises sign-in, roles, maker-checker,
  uploads, the decoder and the pipeline.
- **A bug the stack found:** the worker logged its job kinds as plain `str`. Strict logging, used in
  every environment but production, refuses plain `str`, so the worker died at start in `dev`.
  Production's lenient mode had hidden it. Fixed with `SafeStr`, and a test now runs under strict
  logging.

### Evidence

`deploy/compose/dev-test.sh` runs in the CI `images` job and was run here. Starting from nothing, it
runs `dev-up --s3` and checks:

- the three sign-ins through Keycloak succeed and are audited as `auth.login`, with no
  `auth.login_failed`;
- the demo form is published through maker-checker;
- 6 synthetic forms are decoded and all 6 documents reach `in_review`, with no dead jobs;
- the worker uses S3, and the filesystem volume stays empty. SeaweedFS held about 80 MB of
  (encrypted) objects;
- a second `dev-up` creates no second tenant and does not seed again. The bucket job sees that the
  bucket exists.

### Consequences

- The development stack is the base for the step 19 end-to-end test: Playwright's Chromium resolves
  `keycloak.localhost` natively.
- Neither image is shipped. Their rows in `docs/licenses.md` are scoped to dev. The Keycloak image is
  built on Red Hat UBI 9 micro, whose EULA permits use and redistribution.
