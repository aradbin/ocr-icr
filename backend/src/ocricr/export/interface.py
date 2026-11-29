"""The ``Exporter`` plugin interface (BUILD_PLAN §4.2 item 4; Phase 1 plan §5.15; ADR 0032).

An exporter delivers one rendered payload of one document to one destination and returns a
receipt, or raises ``DeliveryError`` with a constant reason code and whether a retry can help.
It never sees anything but the payload bytes and the destination's settings, and it must be
idempotent per ``delivery_id``: the queue delivers jobs at least once, so a crash after a
delivery but before its receipt was stored repeats it with the same ID.

Exporters never log payloads, file names built from them, or remote error messages (T60).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from ocricr.admin.api import DestinationView
from ocricr.core.ids import DeliveryId, DocumentId, TenantId
from ocricr.core.safe import SafeStr


@dataclass(frozen=True, slots=True)
class Payload:
    body: bytes
    content_type: str
    extension: str
    """``json`` or ``csv``: file-drop names end in it."""
    sha256: str

    @classmethod
    def of(cls, body: bytes, content_type: str, extension: str) -> Payload:
        return cls(body, content_type, extension, hashlib.sha256(body).hexdigest())


@dataclass(frozen=True, slots=True)
class Delivery:
    tenant: TenantId
    delivery_id: DeliveryId
    """The idempotency key: the same delivery repeated carries the same ID."""
    document_id: DocumentId
    destination: DestinationView
    signing_key: bytes | None = field(default=None, repr=False)
    """The destination's webhook signing secret, out of its seal; never logged."""


@dataclass(frozen=True, slots=True)
class Receipt:
    target: str | None = None
    """Where it went, without content: the file name for a file drop."""
    response_status: int | None = None
    """The receiver's HTTP status, for exporters that have one."""


class DeliveryError(Exception):
    def __init__(
        self, reason: SafeStr, *, retryable: bool, response_status: int | None = None
    ) -> None:
        if not isinstance(reason, SafeStr):
            raise TypeError("delivery failure reasons must be SafeStr codes")
        super().__init__(str(reason))
        self.reason, self.retryable = reason, retryable
        self.response_status = response_status
        """The receiver's HTTP status when it answered with a refusal (kept in the receipt)."""


@runtime_checkable
class Exporter(Protocol):
    kind: str
    """The destination kind it serves, e.g. ``file_drop``."""

    def deliver(self, delivery: Delivery, payload: Payload) -> Receipt: ...
