# 0014. Allow the permissive licenses of Pillow, NumPy and their bundled libraries

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (approved "allow everywhere" on 2026-11-24); agent
- **Related:** BUILD_PLAN §1 rule 5, §5.2; ADRs 0011, 0013

## Context

The demo form, the synthetic generator (Phase 0) and the image pipeline (Phase 1) need to decode,
draw and transform images and render text with TrueType fonts. In Python this means **Pillow** and
**NumPy**; every alternative (OpenCV, scikit-image, imageio) depends on NumPy and usually Pillow too.

Their licenses are permissive but not on the BUILD_PLAN default list:

- Pillow: **MIT-CMU** (HPND family). Its wheels bundle libjpeg-turbo (IJG, BSD-3-Clause, Zlib),
  libpng (libpng), zlib (Zlib), libtiff (libtiff), FreeType (dual FTL / GPL-2.0; we use it under FTL),
  HarfBuzz (MIT), lcms2 (MIT), OpenJPEG (BSD-2-Clause), libwebp and libavif (BSD), brotli (MIT),
  zstd (BSD-3-Clause), xz (0BSD), libxcb and libXau (MIT).
- NumPy: **BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0**. Its wheels bundle OpenBLAS
  (BSD-3-Clause), LAPACK (BSD-3-Clause-Open-MPI) and **libgfortran under GPL-3.0-or-later WITH
  GCC-exception-3.1**. The GCC Runtime Library Exception explicitly allows combining the runtime with
  proprietary programs.

Verified 2026-11-24 from the license files inside the Pillow 13.0.0 and NumPy 2.5.5 manylinux wheels.

## Options

1. Allow these licenses everywhere (shipped and development code).
2. Allow them for development tools now, decide again before Phase 1.
3. Do not allow them (no practical way to do image work in Python).

## Decision

Option 1, approved by the human. The licenses listed above are added to the allowlist in
`licenses/policy.toml`, and the GCC Runtime Library Exception is accepted for the runtime libraries
bundled in NumPy. Notice-preserving obligations (copyright notices, FreeType's credit clause) are met by
a third-party notices file generated for every release (Phase 3 release tooling).

**segno** (QR code generation, BSD-3-Clause per its LICENSE file; metadata says only "BSD") is added
for drawing QR codes on synthetic templates.

## Consequences

- Phase 1 can use Pillow and NumPy for intake and preprocessing without another approval. Pillow and
  the image codecs it bundles are the main attack surface for untrusted scans (BUILD_PLAN §5.2): they
  must be kept patched (Dependabot, OSV-Scanner) and run in the isolated decoding worker.
- **OpenCV is not covered.** Its `opencv-python(-headless)` wheels bundle FFmpeg (LGPL) and other
  libraries; it needs its own review before Phase 1 registration work.
- Release tooling must produce a third-party notices file covering all bundled libraries.
