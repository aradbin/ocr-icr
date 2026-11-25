"""Filesystem ``ObjectStore`` for single-node installs (Tier S, ADR 0004).

Layout: ``<root>/<tenant>/<key>.obj``. The ``.obj`` suffix lets ``a`` and ``a/b`` both exist as
keys. Each file holds the object's bytes followed by a trailer (JSON info, its length, a magic
marker), so data and metadata are written and replaced together, atomically.

Writes go to a temporary file under ``<root>/.tmp`` (same filesystem), are fsynced, then
published: write-once puts use ``os.link``, which fails if the target exists, so two concurrent
writers can't both win; overwrites use an atomic rename. Files are created ``0600`` and
directories ``0700``.

Encryption is not done here: wrap the store in ``EncryptedObjectStore`` (ADR 0021).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import struct
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Final

from ocricr.core.ids import TenantId
from ocricr.core.storage import (
    CHUNK_SIZE,
    ObjectExistsError,
    ObjectInfo,
    ObjectKey,
    ObjectMeta,
    ObjectNotFoundError,
    StorageError,
    check_content_type,
    resolve_meta,
)

_SUFFIX: Final = ".obj"
_MAGIC: Final = b"OCRIOBJ1"
_TRAILER_TAIL: Final = struct.Struct(">Q8s")  # JSON length, magic


class CorruptObjectError(StorageError):
    """A stored file has no valid trailer (truncated or not written by this store)."""


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class FilesystemObjectStore:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._tmp = root / ".tmp"
        self._tmp.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _path(self, tenant: TenantId, key: ObjectKey) -> Path:
        return self._root / str(tenant) / (key.value + _SUFFIX)

    # ---------------------------------------------------------------- writing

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
        target = self._path(tenant, key)
        if not overwrite and target.exists():
            raise ObjectExistsError("object already exists")
        tmp = self._tmp / secrets.token_hex(16)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            digest, size = hashlib.sha256(), 0
            with os.fdopen(fd, "wb") as out:
                for chunk in chunks:
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                info = ObjectInfo(key, size, digest.hexdigest(), content_type, resolve_meta(meta))
                header = json.dumps(
                    {
                        "size": info.size,
                        "sha256": info.sha256,
                        "content_type": info.content_type,
                        "meta": dict(info.meta),
                    },
                    separators=(",", ":"),
                ).encode()
                out.write(header)
                out.write(_TRAILER_TAIL.pack(len(header), _MAGIC))
                out.flush()
                os.fsync(out.fileno())
            self._publish(tmp, target, overwrite=overwrite)
            return info
        finally:
            tmp.unlink(missing_ok=True)

    def _publish(self, tmp: Path, target: Path, *, overwrite: bool) -> None:
        parent = target.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if overwrite:
            tmp.replace(target)
        else:
            try:
                os.link(tmp, target)
            except FileExistsError:
                raise ObjectExistsError("object already exists") from None
        _fsync_dir(parent)

    # ---------------------------------------------------------------- reading

    def _read_info(self, key: ObjectKey, path: Path) -> ObjectInfo:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            end = f.tell()
            if end < _TRAILER_TAIL.size:
                raise CorruptObjectError("stored object has no trailer")
            f.seek(end - _TRAILER_TAIL.size)
            length, magic = _TRAILER_TAIL.unpack(f.read(_TRAILER_TAIL.size))
            if magic != _MAGIC or length > end - _TRAILER_TAIL.size:
                raise CorruptObjectError("stored object has no valid trailer")
            f.seek(end - _TRAILER_TAIL.size - length)
            header = json.loads(f.read(length))
        if header["size"] != end - _TRAILER_TAIL.size - length:
            raise CorruptObjectError("stored object size does not match its trailer")
        return ObjectInfo(
            key,
            header["size"],
            header["sha256"],
            header["content_type"],
            resolve_meta(header["meta"]),
        )

    def head(self, tenant: TenantId, key: ObjectKey) -> ObjectInfo | None:
        path = self._path(tenant, key)
        try:
            return self._read_info(key, path)
        except FileNotFoundError:
            return None

    def get(self, tenant: TenantId, key: ObjectKey) -> bytes:
        return b"".join(self.get_stream(tenant, key))

    def get_stream(self, tenant: TenantId, key: ObjectKey) -> Iterator[bytes]:
        path = self._path(tenant, key)
        try:
            info = self._read_info(key, path)
            f = path.open("rb")
        except FileNotFoundError:
            raise ObjectNotFoundError("object not found") from None
        with f:
            remaining = info.size
            while remaining > 0:
                chunk = f.read(min(CHUNK_SIZE, remaining))
                if not chunk:
                    raise CorruptObjectError("stored object is shorter than recorded")
                remaining -= len(chunk)
                yield chunk

    # ---------------------------------------------------------------- other

    def delete(self, tenant: TenantId, key: ObjectKey) -> bool:
        path = self._path(tenant, key)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        _fsync_dir(path.parent)
        return True

    def list(self, tenant: TenantId, prefix: ObjectKey | None = None) -> Iterator[ObjectInfo]:
        base = self._root / str(tenant)
        candidates: list[Path] = []
        if prefix is None:
            candidates.extend(base.rglob("*" + _SUFFIX))
        else:
            exact = base / (prefix.value + _SUFFIX)
            if exact.is_file():
                candidates.append(exact)
            below = base / prefix.value
            if below.is_dir():
                candidates.extend(below.rglob("*" + _SUFFIX))
        keys = sorted(
            (ObjectKey(p.relative_to(base).as_posix()[: -len(_SUFFIX)]) for p in candidates),
            key=lambda k: k.value,
        )
        for key in keys:
            with contextlib.suppress(FileNotFoundError):  # deleted while listing
                yield self._read_info(key, self._path(tenant, key))
