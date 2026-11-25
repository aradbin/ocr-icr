"""Object storage interface (BUILD_PLAN §2.2: S3-compatible API behind an abstraction).

Backends: ``FilesystemObjectStore`` (Tier S) and ``S3ObjectStore`` (Tier M/L), ADR 0004.
``EncryptedObjectStore`` wraps either so they only ever see ciphertext (ADR 0021).
``InMemoryObjectStore`` is the reference implementation used by the contract tests that every
backend must pass.

Design rules:

- Every call is scoped to a tenant; one tenant can never address another tenant's objects.
- Objects are **write-once by default** (originals must never change); overwriting must be explicit.
- Keys are opaque, validated relative paths built from IDs and code-defined names, never from
  uploaded file names.
- The store records size and SHA-256 for every object, so callers can verify integrity.
- Objects may carry a few code-defined metadata entries (``ObjectMeta``), never document content.
- Large objects are streamed in chunks (``put_stream``/``get_stream``) instead of held in memory.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, Protocol, Self

from ocricr.core.ids import TenantId

_SEGMENT_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,127}$")
_CONTENT_TYPE_RE: Final = re.compile(r"^[a-z0-9][a-z0-9.+\-]*/[a-z0-9][a-z0-9.+\-]*$")
_META_KEY_RE: Final = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_META_VALUE_RE: Final = re.compile(r"^[A-Za-z0-9._:/+=\-]{0,200}$")
MAX_KEY_LENGTH: Final = 512
MAX_META_ENTRIES: Final = 8
CHUNK_SIZE: Final = 1024 * 1024
"""Chunk size of streamed reads."""

type ObjectMeta = Mapping[str, str]
"""Small code-defined metadata: keys ``[a-z][a-z0-9-]*``, values ``[A-Za-z0-9._:/+=-]*``."""


class StorageError(Exception):
    """Base class for storage errors."""


class ObjectNotFoundError(StorageError):
    pass


class ObjectExistsError(StorageError):
    pass


@dataclass(frozen=True, slots=True)
class ObjectKey:
    """A validated, tenant-relative object key such as ``documents/doc_<hex>/original``."""

    value: str

    def __post_init__(self) -> None:
        if len(self.value) > MAX_KEY_LENGTH:
            raise ValueError("object key too long")
        segments = self.value.split("/")
        if not all(_SEGMENT_RE.fullmatch(s) and s not in {".", ".."} for s in segments):
            raise ValueError(
                "object key segments must match [A-Za-z0-9][A-Za-z0-9._-]* (no empty, '.' or '..')"
            )

    @classmethod
    def of(cls, *segments: object) -> Self:
        """Join IDs and code-defined names into a key: ``ObjectKey.of("documents", doc_id)``."""
        return cls("/".join(str(s) for s in segments))

    def is_under(self, prefix: ObjectKey) -> bool:
        return self.value == prefix.value or self.value.startswith(prefix.value + "/")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class ObjectInfo:
    key: ObjectKey
    size: int
    sha256: str
    content_type: str
    meta: ObjectMeta = field(default_factory=lambda: MappingProxyType({}))


def check_meta(meta: ObjectMeta) -> ObjectMeta:
    """Validate metadata and return an immutable copy."""
    if len(meta) > MAX_META_ENTRIES:
        raise ValueError(f"at most {MAX_META_ENTRIES} metadata entries")
    for key, value in meta.items():
        if not isinstance(key, str) or not _META_KEY_RE.fullmatch(key):  # type: ignore[redundant-expr]
            raise ValueError("metadata keys must match [a-z][a-z0-9-]{0,31}")
        if not isinstance(value, str) or not _META_VALUE_RE.fullmatch(value):  # type: ignore[redundant-expr]
            raise ValueError("metadata values must match [A-Za-z0-9._:/+=-]{0,200}")
    return MappingProxyType(dict(meta))


class ObjectStore(Protocol):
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
        """Store ``data``. Raises ObjectExistsError if the key exists and ``overwrite`` is False."""
        ...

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
        """Store a stream without holding it in memory.

        ``meta`` may be a callable, evaluated after the last chunk has been consumed (for values
        computed while streaming, such as a digest of the plaintext).
        """
        ...

    def get(self, tenant: TenantId, key: ObjectKey) -> bytes:
        """Raises ObjectNotFoundError if absent."""
        ...

    def get_stream(self, tenant: TenantId, key: ObjectKey) -> Iterator[bytes]:
        """Chunks of the object. Raises ObjectNotFoundError (on first ``next``) if absent."""
        ...

    def head(self, tenant: TenantId, key: ObjectKey) -> ObjectInfo | None: ...

    def delete(self, tenant: TenantId, key: ObjectKey) -> bool:
        """Returns True if an object was deleted."""
        ...

    def list(self, tenant: TenantId, prefix: ObjectKey | None = None) -> Iterator[ObjectInfo]:
        """Objects of ``tenant`` under ``prefix``, in key order."""
        ...


def check_content_type(content_type: str) -> None:
    if not _CONTENT_TYPE_RE.fullmatch(content_type):
        raise ValueError("content_type must be a bare media type such as 'image/tiff'")


def resolve_meta(meta: ObjectMeta | Callable[[], ObjectMeta] | None) -> ObjectMeta:
    if meta is None:
        return MappingProxyType({})
    return check_meta(meta() if callable(meta) else meta)


def chunked(data: bytes, size: int = CHUNK_SIZE) -> Iterator[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]


class InMemoryObjectStore:
    """Reference implementation for tests. Not for production use."""

    def __init__(self) -> None:
        self._objects: dict[tuple[TenantId, ObjectKey], tuple[bytes, ObjectInfo]] = {}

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
        if not overwrite and (tenant, key) in self._objects:
            raise ObjectExistsError("object already exists")
        data = b"".join(chunks)
        info = ObjectInfo(
            key, len(data), hashlib.sha256(data).hexdigest(), content_type, resolve_meta(meta)
        )
        if not overwrite and (tenant, key) in self._objects:
            raise ObjectExistsError("object already exists")
        self._objects[(tenant, key)] = (data, info)
        return info

    def get(self, tenant: TenantId, key: ObjectKey) -> bytes:
        try:
            return self._objects[(tenant, key)][0]
        except KeyError:
            raise ObjectNotFoundError("object not found") from None

    def get_stream(self, tenant: TenantId, key: ObjectKey) -> Iterator[bytes]:
        yield from chunked(self.get(tenant, key))

    def head(self, tenant: TenantId, key: ObjectKey) -> ObjectInfo | None:
        entry = self._objects.get((tenant, key))
        return entry[1] if entry else None

    def delete(self, tenant: TenantId, key: ObjectKey) -> bool:
        return self._objects.pop((tenant, key), None) is not None

    def list(self, tenant: TenantId, prefix: ObjectKey | None = None) -> Iterator[ObjectInfo]:
        infos = [
            info
            for (t, k), (_, info) in self._objects.items()
            if t == tenant and (prefix is None or k.is_under(prefix))
        ]
        yield from sorted(infos, key=lambda i: i.key.value)
