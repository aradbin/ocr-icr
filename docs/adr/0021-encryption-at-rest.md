# 0021. Encryption at rest: envelope encryption of objects and field values

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 1 plan approval, §5.3; ADR 0009 runtime decisions); agent
- **Related:** BUILD_PLAN §5.2 (data protection); ADRs 0004, 0009, 0019, 0020; threat model T11, T50,
  T51

## Context

Scans, page images, crops and typed values are personal data: government IDs, financial data and
biometrics (photos, signatures). BUILD_PLAN §5.2 asks for encryption at rest with envelope encryption,
keys in the bank's HSM/KMS when available, and documented rotation. ADR 0009 fixed where keys come
from:
- file secrets;
- bank KMS plugins;
- no bundled secrets manager.

This ADR decides the scheme.

Encryption sits in the application, not in the storage service. The same protection then holds on a
local disk, on SeaweedFS and on a bank's S3 appliance, and storage administrators never see plaintext.

## Options

| Option | Notes |
|---|---|
| **Per-tenant data key (DEK) wrapped by a key-encryption key (KEK); per-write subkey via HKDF and a random salt; AES-256-GCM in 1 MiB chunks** | One key lookup per tenant and purpose (cached). No per-object key storage. Counter nonces are safe because every write has its own subkey |
| Random DEK per object, wrapped and stored with the object | Simple, but one KEK operation per object. With a remote HSM/KMS that is a network call per crop |
| One long-lived AES-GCM key with random nonces | GCM's random-nonce limit (about 2³² messages per key) is reachable at bank volumes over years; nonce reuse breaks both confidentiality and integrity |
| Storage-side encryption (S3 SSE, disk encryption only) | Storage administrators and backups would see plaintext; it depends on each backend |

AES-256-GCM from `cryptography` (Apache-2.0 OR BSD-3-Clause; OpenSSL inside). AES-GCM-SIV or
XChaCha20-Poly1305 would make nonce misuse harmless, but per-write subkeys already remove the nonce
problem, and AES-GCM has hardware support on the reference Xeon servers.

## Decision

**Key hierarchy:**
- **KEK:** `AesKek` from a 32-byte file secret (`keys.kek_file`, base64), or a bank HSM/KMS plugin
  implementing `KeyEncryptionKey` (wrap, unwrap, stable non-secret `key_id`). Retired KEKs
  (`keys.old_kek_files`) only unwrap.
- **DEK:** 256-bit, one per tenant and purpose (`objects`, `field_values`), versioned. Stored only in
  wrapped form in `core_data_keys`:
  - under row-level security;
  - insert-only for the application role;
  - the wrap is bound to tenant, purpose and version.

  Concurrent first use agrees on one key: the insert does nothing if another process created it.
- **Subkey:** HKDF-SHA256(DEK, random 128-bit salt, label) for every object write and every sealed
  value.

**Objects:** `EncryptedObjectStore` wraps any `ObjectStore`:
- **Header:** magic, DEK version, salt and chunk size.
- **Chunks:** 1 MiB each, nonce = chunk index.
- **Associated data of each chunk:** header, tenant, object key, chunk index and a final-chunk flag.
  Swapping ciphertext between keys or tenants, and reordering, dropping, repeating, truncating or
  extending chunks all fail authentication.
- **Backend metadata:** plaintext size, SHA-256 and content type are kept as backend metadata, so
  `head` and `list` don't need decryption. The plaintext SHA-256 is not treated as secret. It serves
  integrity and evidence checks, and it only confirms a document to someone who already holds an exact
  copy.
- **Streaming reads:** `get_stream` authenticates every chunk before yielding it. It checks
  truncation and the whole-object digest at the end, so callers treat streamed data as unverified
  until the stream ends without `IntegrityError`.

**Database values:** `ValueCipher.seal(tenant, context, plaintext)` for typed and final field values
(Phase 1 steps 15–17). The `context` names the row and column, and is bound as associated data, so a
value copied to another row fails.

**Rotation:**
- **New DEK version:** `DataKeyRing.rotate`. New writes use it; old versions stay readable.
- **New KEK:** configure it as current and keep the old one in `old_kek_files` until every data key
  has been re-wrapped. Re-wrapping touches only `core_data_keys`, never the data. The re-wrap command
  and the rotation runbook are Phase 3 work.

**Secrets:** `ocricr.core.secrets` reads file secrets: text (passwords, S3 keys) or base64 keys.
Settings hold paths only. This is the "file" provider of ADR 0009; bank vault or KMS plugins come per
bank.

## Evidence (tests, all in CI)

- **Plaintext never reaches the backend:** a canary is absent from the stored bytes; the backend only
  sees `application/vnd.ocricr.encrypted`.
- **Tampering:** a flipped bit anywhere (header, salt, version, chunk body, tag) is detected.
- **Chunk attacks:** dropping the final or a middle chunk, swapping or repeating chunks, appending
  bytes, and a header-only object are all detected.
- **Moving ciphertext:** copying ciphertext to another key, or to the same key of another tenant, fails.
- **Overwrites** produce different ciphertext (fresh subkey).
- **Rotation:** after a DEK rotation old objects stay readable; after a KEK rotation old keys unwrap
  through the retired KEK, and without it fail with `UnknownKeyError`.
- **Key table:** data keys are only visible within their tenant (RLS), are stored wrapped, and can't
  be deleted by the application role.
- **Concurrency:** 6 threads, each with its own key ring, using a tenant's key for the first time at
  once agree on one key.
- **Sealed values** are bound to tenant and context; any bit flip is detected.
- **The contract suite** runs on `EncryptedObjectStore` over the filesystem store, including chunk
  boundary sizes (0, 1, 1 MiB − 1, 1 MiB, 3 MiB + 7) and an 11 MB object.
- **A bug found by these tests:** chunks that arrived in the same backend read as the header were not
  decrypted until more data came. Large reads were therefore broken for objects with several chunks
  in the first read. It is fixed; the small-chunk tests cover it.

## Consequences

- **Without a bank HSM/KMS**, the KEK is a file secret on separate, restricted storage, and the bank
  formally accepts that risk (ADR 0009). KMS plugins implement `KeyEncryptionKey` without changing
  data formats.
- **Losing a KEK makes data unrecoverable.** KEK backup and escrow go into the Phase 3 key-management
  runbook, and the installer will refuse to start without a KEK.
- **CPU cost:** AES-GCM runs at GB/s with AES-NI. It is measured with the pipeline benchmarks (step 4
  onwards).
- **Licensing:** `cryptography` 50 depends on `cffi` 2.x, which is now **MIT-0**, the same pending
  question as `scramp` (ADR 0020). Both are marked `pending` until you decide.
