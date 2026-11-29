"""File-drop exporter (Phase 1 plan §5.15; ADR 0032).

Writes ``<document id>.<delivery id>.<json|csv>`` into ``<drop_root>/<tenant id>/<folder>``:

- **Confined:** the folder must resolve, symlinks included, inside the tenant's directory, which
  the installer creates (as for watched folders, ADR 0039). Missing folders below it are created
  (mode 750); anything in the way that is not a real directory fails the delivery.
- **Atomic:** the bytes go to a hidden temporary file in the same folder (``O_EXCL``,
  ``O_NOFOLLOW``, mode 640), are flushed to disk, then renamed to the final name, and the folder
  is flushed. A reader never sees a partial file; a crash leaves at most a hidden ``.tmp-`` file.
- **Idempotent:** the name holds the delivery ID, so a repeated delivery replaces its own file
  with the same bytes.
"""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path
from typing import Final

from ocricr.core.safe import SafeStr
from ocricr.export.interface import Delivery, DeliveryError, Payload, Receipt

KIND: Final = "file_drop"
TEMP_PREFIX: Final = ".tmp-"


def _fail(code: str, *, retryable: bool) -> DeliveryError:
    return DeliveryError(SafeStr(code), retryable=retryable)


class FileDropExporter:
    kind = KIND

    def __init__(self, root: Path | None) -> None:
        if root is not None and not root.is_absolute():
            raise ValueError("export.drop_root must be an absolute path")
        self.root = root

    def folder(self, delivery: Delivery) -> Path:
        """The destination's folder, created if missing; raises ``DeliveryError``."""
        if self.root is None:
            raise _fail("drop_root_unset", retryable=False)
        relative = delivery.destination.folder
        if relative is None:
            raise _fail("destination_invalid", retryable=False)
        try:
            tenant_dir = (self.root / str(delivery.tenant)).resolve(strict=True)
        except OSError:
            raise _fail("drop_folder_unavailable", retryable=True) from None
        if not tenant_dir.is_dir():
            raise _fail("drop_folder_unavailable", retryable=True)
        path = tenant_dir
        for part in relative.split("/"):
            path = path / part
            try:
                path.mkdir(mode=0o750)
            except FileExistsError:
                pass
            except OSError:
                raise _fail("drop_folder_unavailable", retryable=True) from None
            try:
                mode = path.lstat().st_mode
            except OSError:
                raise _fail("drop_folder_unavailable", retryable=True) from None
            if not stat.S_ISDIR(mode):
                raise _fail("drop_folder_unavailable", retryable=True)
        resolved = path.resolve()
        if not resolved.is_relative_to(tenant_dir):
            raise _fail("drop_folder_unavailable", retryable=True)
        return resolved

    def deliver(self, delivery: Delivery, payload: Payload) -> Receipt:
        folder = self.folder(delivery)
        name = f"{delivery.document_id}.{delivery.delivery_id}.{payload.extension}"
        temp = folder / f"{TEMP_PREFIX}{secrets.token_hex(8)}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(temp, flags, 0o640)
            try:
                view = memoryview(payload.body)
                while view:
                    written = os.write(fd, view)
                    view = view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            temp.replace(folder / name)
            directory = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            temp.unlink(missing_ok=True)
            raise _fail("drop_write_failed", retryable=True) from None
        return Receipt(target=name)
