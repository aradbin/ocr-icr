# 0004. Object storage: filesystem for Tier S, the bank's S3 where it exists, SeaweedFS otherwise

- **Status:** Accepted (backends implemented and verified against the contract in Phase 1)
- **Date:** 2026-11-24
- **Deciders:** human (BUILD_PLAN §2.2 and Phase 0 plan approval); agent
- **Related:** BUILD_PLAN §2.2, §2.3, §5.2; ADR 0009 (envelope encryption), ADR 0012 (storage contract)

## Context

BUILD_PLAN §2.2 fixes an S3-compatible API behind an abstraction plus a local filesystem backend, and
excludes MinIO Community Edition (binaries discontinued, repository archived). This ADR picks the S3
server we bundle when a bank has none. The contract every backend must pass already exists
(`ObjectStore`, ADR 0012): tenant scoping, write-once by default, SHA-256 per object.

## Options (checked 2026-11-24 against each project's repository and releases)

| Option | Licence | Maturity | Notes |
|---|---|---|---|
| **Filesystem backend** (ours) | ours | — | Tier S default: one server, no extra service; encrypted volume plus our envelope encryption |
| **Bank-provided S3** (e.g. their Ceph RGW or appliance) | theirs | theirs | Preferred at Tier M/L when it exists: the bank already operates, backs up and monitors it |
| **SeaweedFS** | Apache-2.0 (core; separate proprietary enterprise edition not used) | Long-running project; 4.x series, latest 4.55; frequent releases | S3 gateway, replication, erasure coding; one Go binary per role; runs in Compose or Kubernetes |
| **RustFS** | Apache-2.0 | 1.0 GA in September 2026; latest 1.0.6 | Promising MinIO replacement, but only a few months of production history |
| **Garage** | AGPL-3.0 | 2.x | Copyleft: needs approval; aimed at geo-distributed small clusters |
| **Ceph RGW** | LGPL (mostly) | Very mature | Heavy to operate; use it only if the bank runs it, through the S3 API |
| MinIO CE | AGPL; binaries discontinued | — | Excluded by BUILD_PLAN §2.2 |

Sources: project repositories (licence files and release tags) and, for context,
[InfoQ on MinIO alternatives](https://www.infoq.com/news/2025/12/minio-s3-api-alternatives),
[RustFS 1.0 GA](https://linuxiac.com/rustfs-1-0-s3-compatible-object-storage-reaches-ga/),
[Garage](https://garagehq.deuxfleurs.fr/).

## Decision

1. **Tier S:** the filesystem backend.
2. **Tier M and L:** the bank's own S3-compatible storage when available; otherwise **bundle SeaweedFS**
   (S3 gateway) at a pinned, scanned version.
3. **RustFS** is re-evaluated in a year, once it has a longer production record. It is a drop-in
   alternative behind the same API.
4. **Encryption and integrity don't depend on the backend:** the application encrypts objects with
   per-tenant keys (ADR 0009) and records SHA-256, so we never rely on server-side encryption.

**Phase 1 verification, before the decision is final in code:** both the filesystem and the
SeaweedFS S3 backends must pass the `ObjectStore` contract tests in CI, plus these checks:
- **write-once:** conditional `PUT` with `If-None-Match: *`; where unsupported, enforce it in the
  application and make the bucket versioned
- multipart upload of large multi-page TIFFs
- listing by prefix at 1 million objects
- the performance benchmark

If SeaweedFS fails any of these, RustFS is tested next.

## Consequences

- One more service only at Tier M/L, and only where the bank has no S3.
- Backups: filesystem and SeaweedFS volumes are backed up with the platform's encrypted backup
  (Phase 3); a bank's S3 follows the bank's own backup policy.
- The S3 client library (e.g. boto3 or another Apache/MIT client) is chosen in the Phase 1 plan.
