# 0008. Dataset versioning: content-addressed manifests, no DVC

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval, §4.8); agent
- **Related:** ADR 0006 (dataset manifest), ADR 0007; Phase 0 plan §4.8

## Context

Golden sets must be frozen, versioned and verifiable, and real images and labels must never leave
the controlled environment. Manifests (opaque IDs and hashes only) may be kept in git.

## Options

1. **DVC** (Apache-2.0): versions data files through git-tracked pointer files and a remote cache.
   Powerful, but adds a tool and its own storage remotes to the controlled environment, and its main
   value (pushing data to remotes) is exactly what we must avoid.
2. **Content-addressed manifests** (already in the schema): every page and truth file is listed with
   its SHA-256. A version is immutable; a change makes a new version with a changelog.

## Decision

Option 2.

- A dataset version is its `manifest.json` (dataset ID, semver version, provenance, generator or
  labeling-guide version, per-file SHA-256, splits by writer/branch group).
- **Frozen means:** the manifest is committed (it holds no personal data), files are write-protected in
  the controlled environment's storage, and `evalharness verify --dataset manifest.json` passes. It
  checks every file against its hash and fails on any change or missing file.
- **Changes** (fixed labels, a data subject's deletion, more items) produce a new version, with an
  entry in the dataset card saying what changed and why. Old versions stay verifiable until their
  retention ends.
- Evaluation reports record dataset ID and version, so every number traces back to an exact set of
  files.

## Consequences

- No extra tooling in the controlled environment.
- Storage and backup of the files themselves follow the data-handling procedure, not git.
- Deleting one person's data creates a new dataset version, and the old one must then be deleted
  too, which the destruction log records.
