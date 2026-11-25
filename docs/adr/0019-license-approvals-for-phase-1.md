# 0019. License approvals for Phase 1: PDFium's bundled licenses, libquadmath, the Mozilla CA bundle, base image OS packages

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (approved the four recommendations of Phase 1 plan §2 item 3 on 2026-11-24); agent
- **Related:** BUILD_PLAN §1 rule 5; CLAUDE.md rule 3; Phase 1 plan §2 item 3 and §6.2; ADRs 0011, 0013, 0014

## Context

While checking Phase 1 candidates (PyPI metadata and the contents of the manylinux wheels, 2026-11-24),
four licensing cases fell outside the allowlist. Each needed a human decision because the components ship
in the product.

1. **pypdfium2 5.15.2** (PDF rasterization candidate, Apache-2.0 / BSD-3-Clause) bundles PDFium and its
   third-party libraries. Most licenses are already allowed. These are not:
   - **BSL-1.0** (Boost Software License), an option for dragonbox;
   - **Unicode-3.0**, for ICU;
   - **Apache-2.0 WITH LLVM-exception**, for llvm-libc and dragonbox;
   - the **AGG 2.3** license (Anti-Grain Geometry, a short permissive notice-only license);
   - **CC-BY-4.0**, which covers pypdfium2's data and documentation files only.

   The build has no JavaScript engine: there are no V8 symbols in `libpdfium.so`.
2. **libquadmath** (GCC's quad-precision math runtime, **LGPL-2.1-or-later**) is bundled, unmodified and
   dynamically linked, in SciPy wheels next to libgfortran. libgfortran is already accepted under the GCC
   Runtime Library Exception (ADR 0014). SciPy is needed by scikit-image (registration candidate) and in
   Phase 2 for calibration.
3. **The Mozilla CA certificate bundle** (**MPL-2.0**, a data file) is shipped as `botocore/cacert.pem`
   and as the `certifi` package (a dependency of httpx and requests).
4. **Container base images** contain OS packages. glibc is LGPL-2.1, and most base images also carry GPL
   utilities (shell, coreutils, package manager).

## Options

For each case: approve, or avoid the component.
- PDF: pypdf image extraction only, which fails on some scan layouts.
- Registration: our own OpenCV build, which costs CI build time.
- CA bundle: no S3 client that vendors it. All maintained ones do.
- Images: build a permissive-only base. A libc-based image without LGPL components is not practical.

## Decision

Approved by the human as recommended:

1. **Allowed for all scopes:** BSL-1.0, Unicode-3.0, `LicenseRef-AGG-2.3`, and the LLVM exception
   (already in `allowed_exceptions`). **CC-BY-4.0** is allowed for data and documentation files inside
   packages, not for code.
2. **libquadmath (LGPL-2.1-or-later)** is accepted as an unmodified, dynamically linked GCC runtime
   library bundled in wheels (SciPy and others), like libgfortran. Other LGPL code in shipped packages
   still needs approval (for example psycopg, zbar, FFmpeg in the OpenCV wheels).
3. **The Mozilla CA bundle (MPL-2.0)** is accepted as unmodified data, in `certifi` and in botocore's
   vendored `cacert.pem`. The product never trusts it: every TLS client is configured with the bank's CA
   bundle, which a test checks once the first TLS client exists.
4. **Base image OS packages:** product images use a minimal base with **no shell, package manager or GPL
   userland**. System runtime libraries (glibc under LGPL-2.1; libgcc and libstdc++ under the GCC
   Runtime Library Exception) are accepted, unmodified. Every OS package is listed in the image's SBOM
   (Syft), and corresponding source is available to a bank on request. The base image itself is chosen
   in a later ADR (Phase 1 plan step 18).

## Consequences

- `licenses/policy.toml` gains the new allowlist entries now. Package-level approvals (`certifi`, and a
  note on `scipy`) are added when the packages enter the lockfile, with this ADR as the reference.
- `docs/licenses.md` records each bundled-library license next to its package, as it does for Pillow and
  NumPy.
- The third-party notices file for releases (Phase 3) must include the BSL-1.0, Unicode, AGG and LLVM
  notices, and the written offer for LGPL system library source.

## Addendum (2026-11-25): MIT-0

Two runtime dependencies turned out to be licensed **MIT-0** (the MIT license without the attribution
clause, so more permissive than MIT):
- `scramp`: pg8000's SCRAM-SHA-256 authentication (ADR 0020);
- `cffi` 2.x: required by `cryptography` (ADR 0021).

**Approved by the human on 2026-11-25 for all scopes.** `MIT-0` is on the allowlist in
`licenses/policy.toml`, and the two `pending` entries are removed.
