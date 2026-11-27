"""Values that may appear in logs, traces, metric labels and job payloads.

BUILD_PLAN §5.2: PII never appears in logs, traces, metrics labels, error reports or crash dumps.
Rather than trying to detect PII in arbitrary text, we allow only value types that cannot carry
document content:

- ``None``, ``bool``, ``float``, and ``int`` with absolute value below 10⁹. Larger integers are
  rejected because NIDs (10/13/17 digits), mobile numbers (11 digits) and account numbers are long
  digit strings that are easy to pass as ints by mistake.
- Enum members (their values are defined in code).
- Typed IDs (``EntityId`` subclasses).
- ``SafeStr``: an identifier-like string defined in code (stage names, model names, versions).
  Restricted to ``[A-Za-z0-9_.:/-]``, at most 128 characters, no run of 6 or more digits.
- Timezone-aware ``datetime`` and ``timedelta``.
- Tuples, lists and frozensets of up to 32 of the scalars above.

Plain ``str`` is never safe. Error messages here never include the rejected value.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from enum import Enum

from ocricr.core.ids import EntityId

MAX_SAFE_INT = 10**9
MAX_SEQUENCE = 32
_SAFE_STR_RE = re.compile(r"^[A-Za-z0-9_.:/\-]{1,128}$")
_LONG_DIGIT_RUN_RE = re.compile(r"\d{6,}")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")

type SafeScalar = (
    bool | int | float | Enum | EntityId | SafeStr | Digest | Count | datetime | timedelta | None
)
type SafeValue = SafeScalar | tuple[SafeScalar, ...] | list[SafeScalar] | frozenset[SafeScalar]


class UnsafeValueError(TypeError):
    """A value that could carry document content or PII was passed where only safe values belong."""


class SafeStr(str):
    """A code-defined, identifier-like string that is safe to log.

    Wrap only constants or values from configuration that you control, never document text, file
    names from uploads, user input or exception messages.
    """

    __slots__ = ()

    def __new__(cls, value: object) -> SafeStr:
        if not isinstance(value, str) or not _SAFE_STR_RE.fullmatch(value):
            raise UnsafeValueError("SafeStr allows 1-128 characters from [A-Za-z0-9_.:/-] only")
        if _LONG_DIGIT_RUN_RE.search(value):
            raise UnsafeValueError("SafeStr may not contain 6 or more consecutive digits")
        return super().__new__(cls, value)


class Digest(str):
    """A SHA-256 digest as 64 lowercase hex characters (audit anchors). Hex digests can contain
    long digit runs, which ``SafeStr`` refuses; this type accepts exactly a digest, nothing else."""

    __slots__ = ()

    def __new__(cls, value: object) -> Digest:
        if not isinstance(value, str) or not _DIGEST_RE.fullmatch(value):
            raise UnsafeValueError("Digest is exactly 64 lowercase hex characters")
        return super().__new__(cls, value)


class Count(int):
    """A non-negative counter or sequence number, which may exceed the size limit that keeps
    identifiers such as phone numbers out of logs. Use only for code-maintained counters."""

    __slots__ = ()

    def __new__(cls, value: object) -> Count:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise UnsafeValueError("Count is a non-negative int")
        return super().__new__(cls, value)


def _scalar_problem(value: object) -> str | None:
    """Reason the scalar is unsafe, or None if it is safe. Never includes the value."""
    if value is None or isinstance(
        value, bool | float | Enum | EntityId | SafeStr | Digest | Count | timedelta
    ):
        return None
    if isinstance(value, int):
        return None if abs(value) < MAX_SAFE_INT else "integer too large (possible identifier)"
    if isinstance(value, datetime):
        return None if value.tzinfo is not None else "naive datetime"
    if isinstance(value, str):
        return "plain str is not allowed; use SafeStr for code-defined identifiers"
    return f"type {type(value).__name__} is not allowed"


def value_problem(value: object) -> str | None:
    """Reason ``value`` is not a SafeValue, or None if it is."""
    if isinstance(value, tuple | list | frozenset):
        if len(value) > MAX_SEQUENCE:
            return f"sequence longer than {MAX_SEQUENCE}"
        for item in value:
            problem = _scalar_problem(item)
            if problem is not None:
                return f"sequence item: {problem}"
        return None
    return _scalar_problem(value)


def check_key(key: object) -> None:
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise UnsafeValueError("keys must be snake_case identifiers of at most 64 characters")


def check_safe_mapping(fields: Mapping[str, object]) -> None:
    """Raise UnsafeValueError naming the first unsafe key (never the value)."""
    for key, value in fields.items():
        check_key(key)
        problem = value_problem(value)
        if problem is not None:
            raise UnsafeValueError(f"field {key!r}: {problem}")
