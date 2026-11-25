# 0004. Object storage: filesystem for Tier S, the bank's S3 where it exists, SeaweedFS otherwise

- **Status:** Accepted. Backends implemented and verified in Phase 1 step 3 (see the addendum).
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

## Addendum (2026-11-24): backends implemented and verified (Phase 1 step 3)

**Decision:**
- `FilesystemObjectStore` for Tier S;
- `S3ObjectStore` on **boto3** for the bank's S3 or bundled **SeaweedFS 4.55**;
- either one wrapped by `EncryptedObjectStore` (ADR 0021).

All of them pass the shared `ObjectStore` contract tests. Those tests now also cover streaming at chunk
boundaries, multipart uploads, metadata, and 8 concurrent write-once writers. SeaweedFS runs in CI from
a pinned, checksum-verified binary (`scripts/start-test-s3.sh`).

### S3 client: boto3 vs obstore (checked 2026-11-24 against SeaweedFS 4.55, local, indicative)

| | boto3 1.44 (Apache-2.0) | obstore 0.12 (MIT) |
|---|---|---|
| Conditional create (`If-None-Match: *`) | Works on `PutObject` and `CompleteMultipartUpload` | Works (`mode="create"`) |
| 50 × 1 MB put + get | 0.91 s | 0.80 s |
| 64 MB upload | 0.43 s | 0.28 s |
| Bundled code | Pure Python; botocore vendors the Mozilla CA bundle (approved as data, ADR 0019) | A Rust extension with ~240 crates. Its SBOM shows only allowed licenses (MIT, Apache-2.0, BSD, ISC, Unicode-3.0, CC0, Zlib) |
| Trust store | `verify=<CA file>`: exactly the bank's CA | rustls with native roots; pinning a single CA file needs extra configuration |
| Maturity | De-facto reference client for S3-compatible appliances | 0.x, fast-moving API |

**boto3 is chosen.** The speed difference is small next to the pipeline's image work. Explicit
CA-bundle control and maturity matter more for banks' S3 appliances. obstore stays a drop-in option
behind the same interface.

### SeaweedFS checks (the conditions of this ADR)

- **Write-once:** the server enforces conditional writes for both single and multipart uploads. A
  concurrent-writers test (8 threads, one key) gets exactly one winner, with the bytes of that one
  writer only.
- **Multipart:** objects above the part size (16 MB by default; 5 MB in tests) are uploaded in parts.
  A failed upload is aborted.
- **Listing:** with 20,000 objects, listing a whole tenant ran at about 9,600 objects/s (about 2
  minutes per million objects extrapolated). Listing one document's prefix took 4.4 ms. The product
  lists per document or batch prefix. Bulk operations such as retention purges will use database
  records, not whole-tenant listings. `S3ObjectStore.list` issues one `HEAD` per object to read its
  metadata, which is fine for those prefix sizes.
- **Differences from AWS S3 found:**
  1. SeaweedFS's filer can't hold an object `a` next to objects under `a/` (`a` becomes a
     directory), so object names carry a `.obj` suffix, as the filesystem store does.
  2. Each bucket reserves volumes: a single-node server needs `-volume.max` raised, or uploads fail
     with `InternalError`. This goes into the installation guide (Phase 3).
  3. Newer default request checksums are disabled (`when_required`) for compatibility.
- **Streaming:** `put_stream` spools to a private temporary file first, because the SHA-256 and any
  metadata computed while streaming must be known before the upload starts. This costs local disk
  equal to the object size (limited by the intake limits, Phase 1 plan §5.4).

### Not done yet

- A 1 million object listing on reference hardware. Extrapolated above; measured with the bank's
  storage in 1b if it provides S3.
- TLS against a real HTTPS endpoint (configuration is tested: an `https` endpoint requires the bank's
  CA file, and `http` is refused in production). This comes with the Compose stack (step 18).
