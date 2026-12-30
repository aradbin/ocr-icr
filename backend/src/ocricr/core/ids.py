"""Typed, time-ordered entity identifiers.

Each entity type has its own ID class, so mixing a ``DocumentId`` with a ``PageId`` is a type error.
IDs are UUIDv7 (RFC 9562): roughly time-ordered, which keeps database indexes compact. The text
form is ``<prefix>_<32 hex digits>``, e.g. ``doc_019a2b3c...``; the prefix makes IDs self-describing
in logs and API payloads, and parsing rejects an ID of the wrong type.

IDs carry no information about document content and are safe to log.
"""

from __future__ import annotations

import re
import secrets
import uuid
from typing import Any, ClassVar, Self

from pydantic import GetCoreSchemaHandler
from pydantic_core import core_schema

from ocricr.core.clock import Clock, SystemClock

_SYSTEM_CLOCK = SystemClock()


def uuid7(unix_ms: int, random_bytes: bytes) -> uuid.UUID:
    """Build a UUIDv7 from a millisecond Unix timestamp and 10 random bytes (RFC 9562 §5.7).

    IDs created within the same millisecond are not ordered among themselves.
    """
    if not 0 <= unix_ms < 1 << 48:
        raise ValueError("timestamp out of range for UUIDv7")
    if len(random_bytes) != 10:
        raise ValueError("UUIDv7 needs exactly 10 random bytes")
    rand_a = int.from_bytes(random_bytes[:2], "big") & 0x0FFF
    rand_b = int.from_bytes(random_bytes[2:], "big") & ((1 << 62) - 1)
    value = (unix_ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    return uuid.UUID(int=value)


class EntityId:
    """Base class for typed IDs. Subclasses set ``prefix``."""

    __slots__ = ("_uuid",)
    prefix: ClassVar[str]
    _PREFIX_RE: ClassVar[re.Pattern[str]] = re.compile(r"^[a-z]{3}$")
    _registry: ClassVar[dict[str, type[EntityId]]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if not cls._PREFIX_RE.fullmatch(cls.prefix):
            raise TypeError(f"{cls.__name__}.prefix must be three lowercase letters")
        if cls.prefix in EntityId._registry:
            raise TypeError(f"ID prefix {cls.prefix!r} is already used")
        EntityId._registry[cls.prefix] = cls

    def __init__(self, value: uuid.UUID) -> None:
        if not isinstance(value, uuid.UUID):
            raise TypeError("EntityId wraps a uuid.UUID; use .parse() for text")
        self._uuid = value

    @classmethod
    def new(cls, clock: Clock | None = None) -> Self:
        now = (clock or _SYSTEM_CLOCK).now()
        return cls(uuid7(int(now.timestamp() * 1000), secrets.token_bytes(10)))

    @classmethod
    def parse(cls, text: str) -> Self:
        prefix, sep, hex_part = text.partition("_")
        if sep != "_" or prefix != cls.prefix or not re.fullmatch(r"[0-9a-f]{32}", hex_part):
            # Do not echo the input: it may be arbitrary user-supplied text.
            raise ValueError(f"not a valid {cls.__name__} (expected '{cls.prefix}_<32 hex>')")
        return cls(uuid.UUID(hex=hex_part))

    @staticmethod
    def parse_any(text: str) -> EntityId:
        """Parse an ID of any registered type from its text form (the prefix picks the class)."""
        prefix = text.partition("_")[0]
        id_type = EntityId._registry.get(prefix)
        if id_type is None:
            raise ValueError("not a valid ID (unknown prefix)")
        return id_type.parse(text)

    @property
    def uuid(self) -> uuid.UUID:
        return self._uuid

    def __str__(self) -> str:
        return f"{self.prefix}_{self._uuid.hex}"

    def __repr__(self) -> str:
        return f"{type(self).__name__}('{self}')"

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, EntityId) and type(other) is type(self) and other._uuid == self._uuid
        )

    def __hash__(self) -> int:
        return hash((self.prefix, self._uuid))

    def __lt__(self, other: Self) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return self._uuid < other._uuid

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        from_text = core_schema.no_info_plain_validator_function(cls.parse)
        return core_schema.json_or_python_schema(
            json_schema=core_schema.chain_schema([core_schema.str_schema(), from_text]),
            python_schema=core_schema.union_schema(
                [
                    core_schema.is_instance_schema(cls),
                    core_schema.chain_schema([core_schema.str_schema(), from_text]),
                ]
            ),
            serialization=core_schema.plain_serializer_function_ser_schema(str),
        )


class TenantId(EntityId):
    prefix = "ten"


class BatchId(EntityId):
    prefix = "bat"


class DocumentId(EntityId):
    prefix = "doc"


class PageId(EntityId):
    prefix = "pag"


class JobId(EntityId):
    prefix = "job"


class UserId(EntityId):
    prefix = "usr"


class SessionId(EntityId):
    prefix = "ses"


class ChangeRequestId(EntityId):
    prefix = "chg"


class ApiClientId(EntityId):
    prefix = "cli"


class SourceId(EntityId):
    prefix = "src"


class TaskId(EntityId):
    prefix = "tsk"


class UploadId(EntityId):
    """One received file (a batch holds many)."""

    prefix = "upl"


class DestinationId(EntityId):
    """An export destination (ADR 0032)."""

    prefix = "dst"


class DeliveryId(EntityId):
    """One delivery of one document to one destination, with its receipt (ADR 0032)."""

    prefix = "dlv"


class DownloadId(EntityId):
    """One finished form downloaded by a person, with its receipt (ADR 0049)."""

    prefix = "dwn"
