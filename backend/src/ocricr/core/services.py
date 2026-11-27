"""Shared construction of kernel services from settings, used by the api and worker entry points."""

from __future__ import annotations

from sqlalchemy import Engine

from ocricr.core.config import Settings
from ocricr.core.crypto import AesKek, DataKeyRing, EncryptedObjectStore, KekRing
from ocricr.core.fsstore import FilesystemObjectStore
from ocricr.core.s3store import s3_store_from_settings
from ocricr.core.secrets import read_key
from ocricr.core.storage import ObjectStore


def build_keys(settings: Settings, engine: Engine) -> DataKeyRing:
    keks = KekRing(
        AesKek(read_key(settings.keys.kek_file)),
        [AesKek(read_key(p)) for p in settings.keys.old_kek_files],
    )
    return DataKeyRing(engine, keks)


def build_store(settings: Settings, keys: DataKeyRing) -> ObjectStore:
    """The encrypted object store over the configured backend (ADRs 0004, 0021)."""
    inner: ObjectStore
    if settings.storage.backend == "s3":
        inner = s3_store_from_settings(settings.storage.s3, settings.environment)
    else:
        inner = FilesystemObjectStore(settings.storage.filesystem_root)
    return EncryptedObjectStore(inner, keys)
