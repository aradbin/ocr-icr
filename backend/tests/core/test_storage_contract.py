"""Contract tests for ObjectStore. Every backend must be added to the ``store`` fixture params.

``encrypted`` wraps the filesystem store in ``EncryptedObjectStore`` (needs PostgreSQL for the data
keys); ``s3`` needs an S3 server (SeaweedFS in CI). Both are skipped locally without them.
"""

import os
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from ocricr.core.config import Environment
from ocricr.core.crypto import AesKek, DataKeyRing, EncryptedObjectStore, KekRing
from ocricr.core.fsstore import FilesystemObjectStore
from ocricr.core.ids import DocumentId, TenantId
from ocricr.core.s3store import s3_store_from_settings
from ocricr.core.storage import (
    CHUNK_SIZE,
    InMemoryObjectStore,
    ObjectExistsError,
    ObjectKey,
    ObjectNotFoundError,
    ObjectStore,
)

BACKENDS = ("memory", "filesystem", "s3", "encrypted")
KEK = AesKek(os.urandom(32))  # one per test session: data keys persist in the session database


@pytest.fixture(params=BACKENDS)
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ObjectStore]:
    if request.param == "memory":
        yield InMemoryObjectStore()
    elif request.param == "filesystem":
        yield FilesystemObjectStore(tmp_path / "objects")
    elif request.param == "s3":
        target = request.getfixturevalue("s3_target")
        yield s3_store_from_settings(target.settings, Environment.TEST)
    else:
        db = request.getfixturevalue("migrated")
        engine = db.engine()
        keys = DataKeyRing(engine, KekRing(KEK))
        yield EncryptedObjectStore(FilesystemObjectStore(tmp_path / "objects"), keys)
        engine.dispose()


TENANT = TenantId.new()
OTHER = TenantId.new()


@pytest.fixture
def key() -> ObjectKey:
    # A fresh key per test: the S3 bucket is shared by the whole session.
    return ObjectKey.of("documents", DocumentId.new(), "original")


def test_put_get_head(store: ObjectStore, key: ObjectKey) -> None:
    info = store.put(TENANT, key, b"abc", content_type="image/tiff")
    assert info.size == 3
    assert info.sha256 == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert store.get(TENANT, key) == b"abc"
    assert store.head(TENANT, key) == info


def test_write_once_by_default(store: ObjectStore, key: ObjectKey) -> None:
    store.put(TENANT, key, b"v1", content_type="image/png")
    with pytest.raises(ObjectExistsError):
        store.put(TENANT, key, b"v2", content_type="image/png")
    store.put(TENANT, key, b"v2", content_type="image/png", overwrite=True)
    assert store.get(TENANT, key) == b"v2"


def test_concurrent_writers_only_one_wins(store: ObjectStore, key: ObjectKey) -> None:
    outcomes: list[str] = []
    lock = threading.Lock()

    def write(n: int) -> None:
        try:
            store.put(TENANT, key, bytes([n]) * 1000, content_type="image/png")
            result = "won"
        except ObjectExistsError:
            result = "lost"
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["lost"] * 7 + ["won"]
    data = store.get(TENANT, key)
    assert len(set(data)) == 1  # one writer's bytes, never a mix


def test_tenants_are_isolated(store: ObjectStore, key: ObjectKey) -> None:
    other_key_space = list(store.list(OTHER))
    store.put(TENANT, key, b"secret", content_type="application/pdf")
    assert store.head(OTHER, key) is None
    with pytest.raises(ObjectNotFoundError):
        store.get(OTHER, key)
    assert list(store.list(OTHER)) == other_key_space
    assert store.delete(OTHER, key) is False
    assert store.get(TENANT, key) == b"secret"


def test_delete_and_missing(store: ObjectStore, key: ObjectKey) -> None:
    store.put(TENANT, key, b"x", content_type="image/png")
    assert store.delete(TENANT, key) is True
    assert store.delete(TENANT, key) is False
    assert store.head(TENANT, key) is None
    with pytest.raises(ObjectNotFoundError):
        store.get(TENANT, key)
    with pytest.raises(ObjectNotFoundError):
        next(store.get_stream(TENANT, key))


def test_list_by_prefix_in_key_order(store: ObjectStore) -> None:
    base = ObjectKey.of("batch", DocumentId.new())
    for name in ["a/2", "a/1", "ab/1", "b/1", "a"]:
        store.put(TENANT, ObjectKey(f"{base}/{name}"), b"", content_type="image/png")
    listed = [i.key.value for i in store.list(TENANT, ObjectKey(f"{base}/a"))]
    assert listed == [f"{base}/a", f"{base}/a/1", f"{base}/a/2"]  # "ab/1" is not under "a"
    everything = [i.key.value for i in store.list(TENANT, base)]
    assert everything == [f"{base}/{n}" for n in ["a", "a/1", "a/2", "ab/1", "b/1"]]


@pytest.mark.parametrize("size", [0, 1, CHUNK_SIZE - 1, CHUNK_SIZE, 3 * CHUNK_SIZE + 7])
def test_streams_round_trip_at_chunk_boundaries(
    store: ObjectStore, key: ObjectKey, size: int
) -> None:
    data = os.urandom(size)
    pieces = [data[i : i + 300_001] for i in range(0, size, 300_001)]
    info = store.put_stream(TENANT, key, iter(pieces), content_type="image/tiff")
    assert info.size == size
    assert store.head(TENANT, key) == info
    assert b"".join(store.get_stream(TENANT, key)) == data
    assert all(len(c) <= CHUNK_SIZE for c in store.get_stream(TENANT, key))


def test_large_object_goes_up_in_parts(store: ObjectStore, key: ObjectKey) -> None:
    data = os.urandom(11 * 1024 * 1024 + 5)  # above the 5 MB test part size of the S3 store
    store.put_stream(TENANT, key, iter([data]), content_type="image/tiff")
    with pytest.raises(ObjectExistsError):
        store.put_stream(TENANT, key, iter([data]), content_type="image/tiff")
    assert store.get(TENANT, key) == data


def test_metadata_round_trips_and_may_be_computed_after_streaming(
    store: ObjectStore, key: ObjectKey
) -> None:
    seen: list[int] = []

    def chunks() -> Iterator[bytes]:
        for n in range(3):
            seen.append(n)
            yield b"x" * 10

    info = store.put_stream(
        TENANT,
        key,
        chunks(),
        content_type="image/png",
        meta=lambda: {"pages": str(len(seen)), "source": "watched-folder"},
    )
    assert dict(info.meta) == {"pages": "3", "source": "watched-folder"}
    head = store.head(TENANT, key)
    assert head is not None
    assert dict(head.meta) == {"pages": "3", "source": "watched-folder"}


@pytest.mark.parametrize(
    "meta", [{"Bad": "x"}, {"ok": "has space"}, {"ok": "ক"}, {f"k{i}": "v" for i in range(9)}]
)
def test_metadata_validated(store: ObjectStore, key: ObjectKey, meta: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="metadata"):
        store.put(TENANT, key, b"", content_type="image/png", meta=meta)


@pytest.mark.parametrize("content_type", ["", "image", "image/tiff; charset=x", "IMAGE/PNG"])
def test_content_type_validated(store: ObjectStore, key: ObjectKey, content_type: str) -> None:
    with pytest.raises(ValueError, match="media type"):
        store.put(TENANT, key, b"", content_type=content_type)


@pytest.mark.parametrize(
    "bad",
    ["", "/abs", "a//b", "../etc/passwd", "a/../b", "a/./b", "a/", "has space", "ক", "x" * 513],
)
def test_object_key_rejects_unsafe_paths(bad: str) -> None:
    with pytest.raises(ValueError, match="object key"):
        ObjectKey(bad)


def test_object_key_helpers() -> None:
    doc = DocumentId.new()
    key = ObjectKey.of("documents", doc, "page-1.png")
    assert str(key) == f"documents/{doc}/page-1.png"
    assert key.is_under(ObjectKey.of("documents", doc))
    assert not key.is_under(ObjectKey("doc"))
