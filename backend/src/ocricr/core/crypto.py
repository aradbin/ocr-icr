"""Envelope encryption at rest (ADR 0021, ADR 0009, threat T50).

Key hierarchy:

- **Key-encryption key (KEK):** held outside the database: a mounted secret file (``AesKek``), or a
  bank HSM/KMS plugin implementing ``KeyEncryptionKey``. It only wraps data keys.
- **Data-encryption key (DEK):** 256-bit, one per tenant and purpose (``objects``,
  ``field_values``), versioned, stored wrapped in ``core_data_keys``. Rotation adds a new version;
  old versions stay for reading.
- **Per-write subkey:** HKDF-SHA256 from the DEK and a random 128-bit salt. Every object or value
  gets its own key, so AES-GCM nonces can be simple counters and no long-lived key approaches GCM's
  random-nonce limits.

Objects are encrypted in 1 MiB chunks. Each chunk's associated data binds the header, the tenant,
the object key, the chunk index and a final-chunk flag, so swapping objects between keys or
tenants, reordering, truncating or extending chunks is detected.
"""

from __future__ import annotations

import hashlib
import os
import struct
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from types import MappingProxyType
from typing import Final, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import Engine, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ocricr.core.db import tenant_transaction
from ocricr.core.ids import TenantId
from ocricr.core.storage import (
    CHUNK_SIZE,
    ObjectInfo,
    ObjectKey,
    ObjectMeta,
    ObjectStore,
    StorageError,
    check_content_type,
    check_meta,
)
from ocricr.core.tables import core_data_keys
from ocricr.core.tenancy import tenant_scope

KEY_BYTES: Final = 32
_TAG: Final = 16
_SALT: Final = 16


class CryptoError(Exception):
    """Decryption or key handling failed. Messages never include key material or data."""


class IntegrityError(CryptoError, StorageError):
    """Ciphertext was altered, truncated, reordered or moved to another key."""


class UnknownKeyError(CryptoError):
    """A wrapped key names a key-encryption key that is not configured."""


# ---------------------------------------------------------------- key-encryption keys


class KeyEncryptionKey(Protocol):
    @property
    def key_id(self) -> str:
        """Stable, non-secret identifier stored next to every key it wraps."""
        ...

    def wrap(self, dek: bytes, context: bytes) -> bytes: ...

    def unwrap(self, wrapped: bytes, context: bytes) -> bytes: ...


class AesKek:
    """A KEK held as a 32-byte secret (file secret, ADR 0009). Wraps with AES-256-GCM."""

    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_BYTES:
            raise CryptoError("key-encryption keys must be 32 bytes")
        self._aead = AESGCM(key)
        self._id = "aes:" + hashlib.sha256(b"ocricr/kek-id/v1" + key).hexdigest()[:16]

    @property
    def key_id(self) -> str:
        return self._id

    def wrap(self, dek: bytes, context: bytes) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._aead.encrypt(nonce, dek, context)

    def unwrap(self, wrapped: bytes, context: bytes) -> bytes:
        try:
            return self._aead.decrypt(wrapped[:12], wrapped[12:], context)
        except InvalidTag:
            raise IntegrityError("wrapped key failed authentication") from None


class KekRing:
    """The current KEK (wraps new keys) plus retired ones (unwrap only)."""

    def __init__(self, current: KeyEncryptionKey, retired: Sequence[KeyEncryptionKey] = ()) -> None:
        self.current = current
        self._by_id = {k.key_id: k for k in (*retired, current)}

    def get(self, key_id: str) -> KeyEncryptionKey:
        try:
            return self._by_id[key_id]
        except KeyError:
            raise UnknownKeyError(
                "data key was wrapped by a key-encryption key not configured"
            ) from None


# ---------------------------------------------------------------- data keys


def _wrap_context(tenant: TenantId, purpose: str, version: int) -> bytes:
    return f"ocricr/dek/v1|{tenant}|{purpose}|{version}".encode()


class DataKeyRing:
    """Per-tenant, per-purpose data keys, stored wrapped in ``core_data_keys`` (RLS-scoped)."""

    PURPOSES: Final = frozenset({"objects", "field_values"})

    def __init__(self, engine: Engine, keks: KekRing) -> None:
        self._engine = engine
        self._keks = keks
        self._cache: dict[tuple[TenantId, str, int], bytes] = {}
        self._active: dict[tuple[TenantId, str], int] = {}
        self._lock = threading.Lock()

    def _check(self, purpose: str) -> None:
        if purpose not in self.PURPOSES:
            raise ValueError("unknown key purpose")

    def active(self, tenant: TenantId, purpose: str) -> tuple[int, bytes]:
        """Current (version, key) for new writes; creates version 1 on first use."""
        self._check(purpose)
        with self._lock:
            version = self._active.get((tenant, purpose))
        if version is None:
            with tenant_scope(tenant), tenant_transaction(self._engine) as conn:
                version = conn.execute(
                    select(func.max(core_data_keys.c.version)).where(
                        core_data_keys.c.tenant_id == tenant, core_data_keys.c.purpose == purpose
                    )
                ).scalar_one_or_none()
            if version is None:
                version = self._create(tenant, purpose, 1)
            with self._lock:
                self._active[(tenant, purpose)] = version
        return version, self.get(tenant, purpose, version)

    def rotate(self, tenant: TenantId, purpose: str) -> int:
        """Add a new version; new writes use it, old versions stay readable."""
        self._check(purpose)
        current, _ = self.active(tenant, purpose)
        version = self._create(tenant, purpose, current + 1)
        with self._lock:
            self._active[(tenant, purpose)] = version
        return version

    def _create(self, tenant: TenantId, purpose: str, version: int) -> int:
        dek = os.urandom(KEY_BYTES)
        kek = self._keks.current
        with tenant_scope(tenant), tenant_transaction(self._engine) as conn:
            conn.execute(
                pg_insert(core_data_keys)
                .values(
                    tenant_id=tenant,
                    purpose=purpose,
                    version=version,
                    kek_id=kek.key_id,
                    wrapped_key=kek.wrap(dek, _wrap_context(tenant, purpose, version)),
                )
                .on_conflict_do_nothing()  # another process created it first: use theirs
            )
        return version

    def get(self, tenant: TenantId, purpose: str, version: int) -> bytes:
        self._check(purpose)
        cache_key = (tenant, purpose, version)
        with self._lock:
            cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        with tenant_scope(tenant), tenant_transaction(self._engine) as conn:
            row = conn.execute(
                select(core_data_keys.c.kek_id, core_data_keys.c.wrapped_key).where(
                    core_data_keys.c.tenant_id == tenant,
                    core_data_keys.c.purpose == purpose,
                    core_data_keys.c.version == version,
                )
            ).one_or_none()
        if row is None:
            raise UnknownKeyError("data key version not found")
        dek = self._keks.get(row.kek_id).unwrap(
            bytes(row.wrapped_key), _wrap_context(tenant, purpose, version)
        )
        with self._lock:
            self._cache[cache_key] = dek
        return dek


def _subkey(dek: bytes, salt: bytes, label: bytes) -> AESGCM:
    key = HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=salt, info=label).derive(dek)
    return AESGCM(key)


# ---------------------------------------------------------------- small values (database fields)

_VALUE_MAGIC: Final = b"OCV1"
_VALUE_HEADER: Final = struct.Struct(">4sI16s")  # magic, DEK version, salt


class ValueCipher:
    """Encrypts small values stored in database rows (typed and final field values).

    ``context`` names where the value lives (e.g. ``review_fields:<row id>:final``) and is bound as
    associated data, so a ciphertext copied to another row or column fails to decrypt.
    """

    PURPOSE: Final = "field_values"

    def __init__(self, keys: DataKeyRing) -> None:
        self._keys = keys

    def seal(self, tenant: TenantId, context: str, plaintext: bytes) -> bytes:
        version, dek = self._keys.active(tenant, self.PURPOSE)
        salt = os.urandom(_SALT)
        header = _VALUE_HEADER.pack(_VALUE_MAGIC, version, salt)
        aead = _subkey(dek, salt, b"ocricr/values/v1")
        return header + aead.encrypt(bytes(12), plaintext, header + f"|{tenant}|{context}".encode())

    def open(self, tenant: TenantId, context: str, sealed: bytes) -> bytes:
        if len(sealed) < _VALUE_HEADER.size + _TAG:
            raise IntegrityError("sealed value too short")
        header = sealed[: _VALUE_HEADER.size]
        magic, version, salt = _VALUE_HEADER.unpack(header)
        if magic != _VALUE_MAGIC:
            raise IntegrityError("not a sealed value")
        aead = _subkey(self._keys.get(tenant, self.PURPOSE, version), salt, b"ocricr/values/v1")
        try:
            return aead.decrypt(
                bytes(12), sealed[_VALUE_HEADER.size :], header + f"|{tenant}|{context}".encode()
            )
        except InvalidTag:
            raise IntegrityError("sealed value failed authentication") from None


# ---------------------------------------------------------------- objects

_OBJECT_MAGIC: Final = b"OCE1"
_OBJECT_HEADER: Final = struct.Struct(">4sI16sI")  # magic, DEK version, salt, chunk size
ENCRYPTED_CONTENT_TYPE: Final = "application/vnd.ocricr.encrypted"
_RESERVED_META: Final = ("enc-type", "enc-size", "enc-sha256")
MAX_USER_META: Final = 5


def _chunk_aad(header: bytes, tenant: TenantId, key: ObjectKey, index: int, final: bool) -> bytes:
    return header + f"|{tenant}|{key.value}|".encode() + struct.pack(">Q?", index, final)


def _nonce(index: int) -> bytes:
    return index.to_bytes(12, "big")


def _rechunk(chunks: Iterable[bytes], size: int) -> Iterator[bytes]:
    buffer = bytearray()
    for chunk in chunks:
        buffer += chunk
        while len(buffer) >= size:
            yield bytes(buffer[:size])
            del buffer[:size]
    yield bytes(buffer)  # final chunk, possibly empty, always shorter than ``size``


class EncryptedObjectStore:
    """Wraps any ``ObjectStore`` so the backend only sees ciphertext.

    ``head`` and ``list`` report the plaintext size, SHA-256 and content type, kept in the backend's
    object metadata. The plaintext SHA-256 is not secret: it serves integrity and evidence checks,
    and only confirms a document to someone who already holds an exact copy (ADR 0021).
    """

    PURPOSE: Final = "objects"

    def __init__(self, inner: ObjectStore, keys: DataKeyRing, chunk_size: int = CHUNK_SIZE) -> None:
        self._inner = inner
        self._keys = keys
        self._chunk = chunk_size

    # -- writing

    def put(
        self,
        tenant: TenantId,
        key: ObjectKey,
        data: bytes,
        *,
        content_type: str,
        overwrite: bool = False,
        meta: ObjectMeta | None = None,
    ) -> ObjectInfo:
        return self.put_stream(
            tenant, key, [data], content_type=content_type, overwrite=overwrite, meta=meta
        )

    def put_stream(
        self,
        tenant: TenantId,
        key: ObjectKey,
        chunks: Iterable[bytes],
        *,
        content_type: str,
        overwrite: bool = False,
        meta: ObjectMeta | Callable[[], ObjectMeta] | None = None,
    ) -> ObjectInfo:
        check_content_type(content_type)
        version, dek = self._keys.active(tenant, self.PURPOSE)
        salt = os.urandom(_SALT)
        header = _OBJECT_HEADER.pack(_OBJECT_MAGIC, version, salt, self._chunk)
        aead = _subkey(dek, salt, b"ocricr/objects/v1")
        digest = hashlib.sha256()
        size = 0

        def ciphertext() -> Iterator[bytes]:
            nonlocal size
            yield header
            pieces = _rechunk(chunks, self._chunk)
            index = 0
            current = next(pieces)
            for following in pieces:
                digest.update(current)
                size += len(current)
                yield aead.encrypt(
                    _nonce(index), current, _chunk_aad(header, tenant, key, index, False)
                )
                index += 1
                current = following
            digest.update(current)
            size += len(current)
            yield aead.encrypt(_nonce(index), current, _chunk_aad(header, tenant, key, index, True))

        user_meta: dict[str, str] = {}

        def backend_meta() -> ObjectMeta:
            resolved = dict(check_meta((meta() if callable(meta) else meta) or {}))
            if len(resolved) > MAX_USER_META or any(k.startswith("enc-") for k in resolved):
                raise ValueError("at most 5 metadata entries, none starting with 'enc-'")
            user_meta.update(resolved)
            return {
                **resolved,
                "enc-type": content_type,
                "enc-size": str(size),
                "enc-sha256": digest.hexdigest(),
            }

        self._inner.put_stream(
            tenant,
            key,
            ciphertext(),
            content_type=ENCRYPTED_CONTENT_TYPE,
            overwrite=overwrite,
            meta=backend_meta,
        )
        return ObjectInfo(
            key, size, digest.hexdigest(), content_type, MappingProxyType(dict(user_meta))
        )

    # -- reading

    @staticmethod
    def _plain_info(info: ObjectInfo) -> ObjectInfo:
        meta = info.meta
        if info.content_type != ENCRYPTED_CONTENT_TYPE or any(
            k not in meta for k in _RESERVED_META
        ):
            raise IntegrityError("object was not written by the encrypted store")
        user = {k: v for k, v in meta.items() if k not in _RESERVED_META}
        return ObjectInfo(
            info.key,
            int(meta["enc-size"]),
            meta["enc-sha256"],
            meta["enc-type"],
            MappingProxyType(user),
        )

    def head(self, tenant: TenantId, key: ObjectKey) -> ObjectInfo | None:
        info = self._inner.head(tenant, key)
        return None if info is None else self._plain_info(info)

    def get(self, tenant: TenantId, key: ObjectKey) -> bytes:
        return b"".join(self.get_stream(tenant, key))

    def get_stream(self, tenant: TenantId, key: ObjectKey) -> Iterator[bytes]:
        """Decrypted chunks. Each chunk is authenticated before it is yielded; truncation and the
        whole-object digest are checked at the end, so treat the data as unverified until the
        stream finishes without ``IntegrityError``."""
        expected = self.head(tenant, key)
        stream = self._inner.get_stream(tenant, key)
        if expected is None:
            yield from stream  # raises ObjectNotFoundError, like the backend
            return
        buffer = bytearray()
        for chunk in stream:
            buffer += chunk
            if len(buffer) >= _OBJECT_HEADER.size:
                break
        if len(buffer) < _OBJECT_HEADER.size:
            raise IntegrityError("encrypted object is truncated")
        header = bytes(buffer[: _OBJECT_HEADER.size])
        del buffer[: _OBJECT_HEADER.size]
        magic, version, salt, chunk_size = _OBJECT_HEADER.unpack(header)
        if magic != _OBJECT_MAGIC:
            raise IntegrityError("not an encrypted object")
        aead = _subkey(self._keys.get(tenant, self.PURPOSE, version), salt, b"ocricr/objects/v1")
        frame = chunk_size + _TAG
        digest, size, index = hashlib.sha256(), 0, 0

        def open_frame(data: bytes, final: bool) -> bytes:
            try:
                plain = aead.decrypt(
                    _nonce(index), data, _chunk_aad(header, tenant, key, index, final)
                )
            except InvalidTag:
                raise IntegrityError("encrypted chunk failed authentication") from None
            digest.update(plain)
            return plain

        def drain() -> Iterator[bytes]:
            nonlocal index, size
            while len(buffer) > frame:  # more data follows, so this frame is not the last
                plain = open_frame(bytes(buffer[:frame]), final=False)
                del buffer[:frame]
                index += 1
                size += len(plain)
                yield plain

        yield from drain()  # frames that arrived together with the header
        for chunk in stream:
            buffer += chunk
            yield from drain()
        if len(buffer) < _TAG or len(buffer) >= frame:
            raise IntegrityError("encrypted object is truncated or extended")
        plain = open_frame(bytes(buffer), final=True)
        size += len(plain)
        if size != expected.size or digest.hexdigest() != expected.sha256:
            raise IntegrityError("decrypted object does not match its recorded digest")
        yield plain

    # -- other

    def delete(self, tenant: TenantId, key: ObjectKey) -> bool:
        return self._inner.delete(tenant, key)

    def list(self, tenant: TenantId, prefix: ObjectKey | None = None) -> Iterator[ObjectInfo]:
        for info in self._inner.list(tenant, prefix):
            yield self._plain_info(info)
