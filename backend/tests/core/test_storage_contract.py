"""Contract tests for ObjectStore. Every backend must be added to the ``store`` fixture params."""

from collections.abc import Callable

import pytest

from ocricr.core.ids import DocumentId, TenantId
from ocricr.core.storage import (
    InMemoryObjectStore,
    ObjectExistsError,
    ObjectKey,
    ObjectNotFoundError,
    ObjectStore,
)

BACKENDS: dict[str, Callable[[], ObjectStore]] = {"memory": InMemoryObjectStore}


@pytest.fixture(params=sorted(BACKENDS))
def store(request: pytest.FixtureRequest) -> ObjectStore:
    return BACKENDS[request.param]()


TENANT = TenantId.new()
OTHER = TenantId.new()
KEY = ObjectKey.of("documents", DocumentId.new(), "original")


def test_put_get_head(store: ObjectStore) -> None:
    info = store.put(TENANT, KEY, b"abc", content_type="image/tiff")
    assert info.size == 3
    assert info.sha256 == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert store.get(TENANT, KEY) == b"abc"
    assert store.head(TENANT, KEY) == info


def test_write_once_by_default(store: ObjectStore) -> None:
    store.put(TENANT, KEY, b"v1", content_type="image/png")
    with pytest.raises(ObjectExistsError):
        store.put(TENANT, KEY, b"v2", content_type="image/png")
    store.put(TENANT, KEY, b"v2", content_type="image/png", overwrite=True)
    assert store.get(TENANT, KEY) == b"v2"


def test_tenants_are_isolated(store: ObjectStore) -> None:
    store.put(TENANT, KEY, b"secret", content_type="application/pdf")
    assert store.head(OTHER, KEY) is None
    with pytest.raises(ObjectNotFoundError):
        store.get(OTHER, KEY)
    assert list(store.list(OTHER)) == []
    assert store.delete(OTHER, KEY) is False
    assert store.get(TENANT, KEY) == b"secret"


def test_delete_and_missing(store: ObjectStore) -> None:
    store.put(TENANT, KEY, b"x", content_type="image/png")
    assert store.delete(TENANT, KEY) is True
    assert store.delete(TENANT, KEY) is False
    assert store.head(TENANT, KEY) is None
    with pytest.raises(ObjectNotFoundError):
        store.get(TENANT, KEY)


def test_list_by_prefix_in_key_order(store: ObjectStore) -> None:
    for key in ["a/2", "a/1", "ab/1", "b/1"]:
        store.put(TENANT, ObjectKey(key), b"", content_type="image/png")
    listed = [i.key.value for i in store.list(TENANT, ObjectKey("a"))]
    assert listed == ["a/1", "a/2"]  # "ab/1" is not under "a"
    assert [i.key.value for i in store.list(TENANT)] == ["a/1", "a/2", "ab/1", "b/1"]


@pytest.mark.parametrize("content_type", ["", "image", "image/tiff; charset=x", "IMAGE/PNG"])
def test_content_type_validated(store: ObjectStore, content_type: str) -> None:
    with pytest.raises(ValueError, match="media type"):
        store.put(TENANT, KEY, b"", content_type=content_type)


@pytest.mark.parametrize(
    "key",
    ["", "/abs", "a//b", "../etc/passwd", "a/../b", "a/./b", "a/", "has space", "ক", "x" * 513],
)
def test_object_key_rejects_unsafe_paths(key: str) -> None:
    with pytest.raises(ValueError, match="object key"):
        ObjectKey(key)


def test_object_key_helpers() -> None:
    doc = DocumentId.new()
    key = ObjectKey.of("documents", doc, "page-1.png")
    assert str(key) == f"documents/{doc}/page-1.png"
    assert key.is_under(ObjectKey.of("documents", doc))
    assert not key.is_under(ObjectKey("doc"))
