"""Envelope encryption: tampering, truncation, reordering, swapping, rotation (ADR 0021)."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, select, text

from ocricr.core.crypto import (
    ENCRYPTED_CONTENT_TYPE,
    AesKek,
    CryptoError,
    DataKeyRing,
    EncryptedObjectStore,
    IntegrityError,
    KekRing,
    UnknownKeyError,
    ValueCipher,
)
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, TenantId
from ocricr.core.storage import InMemoryObjectStore, ObjectKey
from ocricr.core.tables import core_data_keys
from ocricr.core.tenancy import tenant_scope

from ..conftest import PgDatabase

CANARY = b"CANARY-Md-Rahim-1990123456789"
CHUNK = 64  # small chunks make multi-chunk attacks cheap to set up


@pytest.fixture
def kek() -> AesKek:
    return AesKek(os.urandom(32))


@pytest.fixture
def keys(migrated: PgDatabase, app_engine: Engine, kek: AesKek) -> DataKeyRing:
    return DataKeyRing(app_engine, KekRing(kek))


@pytest.fixture
def backend() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def store(backend: InMemoryObjectStore, keys: DataKeyRing) -> EncryptedObjectStore:
    return EncryptedObjectStore(backend, keys, chunk_size=CHUNK)


@pytest.fixture
def tenant() -> TenantId:
    return TenantId.new()


def key() -> ObjectKey:
    return ObjectKey.of("documents", DocumentId.new(), "original")


def _frames(raw: bytes) -> tuple[bytes, list[bytes]]:
    header, body = raw[:28], raw[28:]
    size = CHUNK + 16
    return header, [body[i : i + size] for i in range(0, len(body), size)]


def _replace_raw(backend: InMemoryObjectStore, tenant: TenantId, k: ObjectKey, raw: bytes) -> None:
    info = backend.head(tenant, k)
    assert info is not None
    backend.put(tenant, k, raw, content_type=info.content_type, overwrite=True, meta=info.meta)


def test_backend_never_sees_plaintext(
    store: EncryptedObjectStore, backend: InMemoryObjectStore, tenant: TenantId
) -> None:
    k = key()
    store.put(tenant, k, CANARY * 20, content_type="image/png")
    raw = backend.get(tenant, k)
    assert CANARY not in raw
    info = backend.head(tenant, k)
    assert info is not None
    assert info.content_type == ENCRYPTED_CONTENT_TYPE
    assert store.get(tenant, k) == CANARY * 20


@pytest.mark.parametrize("position", [0, 5, 27, 28, 40, -1])
def test_any_flipped_byte_is_detected(
    store: EncryptedObjectStore, backend: InMemoryObjectStore, tenant: TenantId, position: int
) -> None:
    k = key()
    store.put(tenant, k, os.urandom(300), content_type="image/png")
    raw = bytearray(backend.get(tenant, k))
    raw[position] ^= 0x01
    _replace_raw(backend, tenant, k, bytes(raw))
    with pytest.raises(CryptoError):  # IntegrityError, or UnknownKeyError for a changed version
        store.get(tenant, k)


def test_truncation_reordering_and_extension_are_detected(
    store: EncryptedObjectStore, backend: InMemoryObjectStore, tenant: TenantId
) -> None:
    k = key()
    store.put(tenant, k, os.urandom(CHUNK * 3 + 10), content_type="image/png")
    header, frames = _frames(backend.get(tenant, k))
    assert len(frames) == 4
    attacks = {
        "drop final chunk": header + b"".join(frames[:3]),
        "drop middle chunk": header + frames[0] + frames[2] + frames[3],
        "swap chunks": header + frames[1] + frames[0] + frames[2] + frames[3],
        "repeat a chunk": header + frames[0] + frames[0] + frames[1] + frames[2] + frames[3],
        "append garbage": header + b"".join(frames) + os.urandom(16),
        "header only": header,
    }
    for raw in attacks.values():
        _replace_raw(backend, tenant, k, raw)
        with pytest.raises(IntegrityError):
            store.get(tenant, k)


def test_ciphertext_moved_to_another_key_or_tenant_fails(
    store: EncryptedObjectStore, backend: InMemoryObjectStore, tenant: TenantId
) -> None:
    a, b = key(), key()
    store.put(tenant, a, b"page one", content_type="image/png")
    store.put(tenant, b, b"page two", content_type="image/png")
    raw_a = backend.get(tenant, a)
    info_a = backend.head(tenant, a)
    assert info_a is not None
    _replace_raw(backend, tenant, b, raw_a)  # copy a's ciphertext over b
    with pytest.raises(IntegrityError):
        store.get(tenant, b)
    other = TenantId.new()
    store.put(other, a, b"other tenant", content_type="image/png")
    _replace_raw(backend, other, a, raw_a)  # same key, different tenant
    with pytest.raises(IntegrityError):
        store.get(other, a)


def test_overwrite_uses_a_fresh_subkey(
    store: EncryptedObjectStore, backend: InMemoryObjectStore, tenant: TenantId
) -> None:
    k = key()
    store.put(tenant, k, b"same", content_type="image/png")
    first = backend.get(tenant, k)
    store.put(tenant, k, b"same", content_type="image/png", overwrite=True)
    assert backend.get(tenant, k) != first


def test_data_key_rotation_keeps_old_objects_readable(
    store: EncryptedObjectStore, keys: DataKeyRing, backend: InMemoryObjectStore, tenant: TenantId
) -> None:
    old, new = key(), key()
    store.put(tenant, old, b"before", content_type="image/png")
    assert keys.rotate(tenant, "objects") == 2
    store.put(tenant, new, b"after", content_type="image/png")
    assert backend.get(tenant, new)[4:8] == (2).to_bytes(4, "big")
    assert store.get(tenant, old) == b"before"
    assert store.get(tenant, new) == b"after"


def test_kek_rotation_and_missing_kek(
    backend: InMemoryObjectStore, app_engine: Engine, kek: AesKek, tenant: TenantId
) -> None:
    k = key()
    EncryptedObjectStore(backend, DataKeyRing(app_engine, KekRing(kek))).put(
        tenant, k, b"wrapped by the old KEK", content_type="image/png"
    )
    new_kek = AesKek(os.urandom(32))
    rotated = EncryptedObjectStore(backend, DataKeyRing(app_engine, KekRing(new_kek, [kek])))
    assert rotated.get(tenant, k) == b"wrapped by the old KEK"
    without_old = EncryptedObjectStore(backend, DataKeyRing(app_engine, KekRing(new_kek)))
    with pytest.raises(UnknownKeyError):
        without_old.get(tenant, k)


def test_data_keys_are_tenant_scoped_and_stored_wrapped(
    keys: DataKeyRing, app_engine: Engine, migrated: PgDatabase
) -> None:
    a, b = TenantId.new(), TenantId.new()
    _, dek_a = keys.active(a, "objects")
    keys.active(b, "objects")
    with tenant_scope(a), tenant_transaction(app_engine) as conn:
        visible = set(conn.execute(select(core_data_keys.c.tenant_id)).scalars())
    assert visible == {a}
    with migrated.admin.connect() as conn:
        stored = conn.execute(text("SELECT wrapped_key FROM core_data_keys")).scalars().all()
    assert all(dek_a not in bytes(w) for w in stored)
    with pytest.raises(Exception, match="permission denied"), app_engine.begin() as conn:
        conn.execute(text("DELETE FROM core_data_keys"))


def test_concurrent_first_use_agrees_on_one_key(
    app_engine: Engine, kek: AesKek, tenant: TenantId
) -> None:
    results: list[bytes] = []
    lock = threading.Lock()

    def first_use() -> None:
        _, dek = DataKeyRing(app_engine, KekRing(kek)).active(tenant, "objects")
        with lock:
            results.append(dek)

    threads = [threading.Thread(target=first_use) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    fresh = DataKeyRing(app_engine, KekRing(kek)).get(tenant, "objects", 1)
    assert set(results) == {fresh}


def test_value_cipher_binds_tenant_and_context(keys: DataKeyRing, tenant: TenantId) -> None:
    cipher = ValueCipher(keys)
    sealed = cipher.seal(tenant, "review_fields:abc:final", CANARY)
    assert CANARY not in sealed
    assert cipher.open(tenant, "review_fields:abc:final", sealed) == CANARY
    assert cipher.seal(tenant, "review_fields:abc:final", CANARY) != sealed
    for wrong_tenant, context in [
        (tenant, "review_fields:xyz:final"),
        (TenantId.new(), "review_fields:abc:final"),
    ]:
        with pytest.raises(CryptoError):
            cipher.open(wrong_tenant, context, sealed)
    with pytest.raises(IntegrityError):
        cipher.open(tenant, "review_fields:abc:final", sealed[:-1] + bytes([sealed[-1] ^ 1]))


def test_reserved_metadata_rejected(store: EncryptedObjectStore, tenant: TenantId) -> None:
    with pytest.raises(ValueError, match="enc-"):
        store.put(tenant, key(), b"", content_type="image/png", meta={"enc-size": "1"})


def test_stream_yields_verified_chunks_and_fails_at_the_end(
    store: EncryptedObjectStore, backend: InMemoryObjectStore, tenant: TenantId
) -> None:
    k = key()
    store.put(tenant, k, os.urandom(CHUNK * 2 + 1), content_type="image/png")
    header, frames = _frames(backend.get(tenant, k))
    _replace_raw(backend, tenant, k, header + frames[0] + frames[1])  # final chunk dropped
    stream: Iterator[bytes] = store.get_stream(tenant, k)
    assert len(next(stream)) == CHUNK  # authenticated chunks still flow
    with pytest.raises(IntegrityError):
        list(stream)
