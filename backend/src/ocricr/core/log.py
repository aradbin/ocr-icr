"""PII-safe structured JSON logging (BUILD_PLAN §5.2; ADR 0012).

Usage::

    from ocricr.core.log import get_logger

    log = get_logger(__name__)
    log.info("document.received", document_id=doc_id, pages=3, source=SafeStr("watched_folder"))

Rules enforced here:

- The event name is a dotted snake_case constant (``stage.completed``), never formatted text.
- Every field value must be a SafeValue (see ``ocricr.core.safe``). In strict mode (development
  and tests) an unsafe value raises ``UnsafeValueError`` at the call site. In production it is
  replaced by a ``[redacted]`` marker and the record is still written, so logging never takes the
  service down.
- Exceptions are logged as their type and stack frames (file, line, function). **Exception messages
  are never logged**, because they often contain the data that caused the error.
- Records from third-party libraries are reduced to logger name and level. In development the
  *unformatted* message template is kept (its arguments are dropped); in production it is dropped
  too, because a library may build its message with an f-string that embeds data.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import sys
import traceback
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from enum import Enum
from types import TracebackType
from typing import IO, Any, Final

from ocricr.core.ids import EntityId
from ocricr.core.safe import UnsafeValueError, check_key, value_problem
from ocricr.core.tenancy import current_tenant

_EVENT_RE: Final = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
_FIELDS_ATTR: Final = "ocricr_fields"
_EVENT_ATTR: Final = "ocricr_event"
REDACTED: Final = "[redacted]"
MAX_FRAMES: Final = 30

_strict = True
_request_id: ContextVar[str | None] = ContextVar("ocricr_request_id", default=None)
_REQUEST_ID_RE: Final = re.compile(r"^req_[0-9a-f]{24}$")


def new_request_id() -> str:
    """A server-generated request ID (never taken from the client: it is logged)."""
    return "req_" + secrets.token_hex(12)


@contextmanager
def request_scope(request_id: str) -> Iterator[str]:
    """Every log record written inside carries ``request_id``."""
    if not _REQUEST_ID_RE.fullmatch(request_id):
        raise UnsafeValueError("request IDs come from new_request_id()")
    token = _request_id.set(request_id)
    try:
        yield request_id
    finally:
        _request_id.reset(token)


def current_request_id() -> str | None:
    return _request_id.get()


def set_strict(strict: bool) -> None:
    """Strict mode raises on unsafe values; non-strict redacts them (see ``configure_logging``)."""
    global _strict
    _strict = strict


def is_strict() -> bool:
    return _strict


def _clean_fields(fields: Mapping[str, object]) -> dict[str, object]:
    cleaned: dict[str, object] = {}
    redacted: list[str] = []
    for key, value in fields.items():
        check_key(key)  # bad keys are a programming error in every mode
        problem = value_problem(value)
        if problem is None:
            cleaned[key] = value
        elif _strict:
            raise UnsafeValueError(f"log field {key!r}: {problem}")
        else:
            cleaned[key] = REDACTED
            redacted.append(key)
    if redacted:
        cleaned["redacted_fields"] = tuple(redacted)
    return cleaned


class Logger:
    """Thin wrapper over a stdlib logger that only accepts safe structured fields."""

    __slots__ = ("_logger",)

    def __init__(self, name: str) -> None:
        self._logger = logging.getLogger(name)

    def _log(
        self,
        level: int,
        event: str,
        fields: Mapping[str, object],
        exc: BaseException | None = None,
    ) -> None:
        if not _EVENT_RE.fullmatch(event) or len(event) > 128:
            raise UnsafeValueError("event names are dotted snake_case constants, e.g. 'stage.done'")
        if not self._logger.isEnabledFor(level):
            return
        exc_info: tuple[type[BaseException], BaseException, TracebackType | None] | None = None
        if exc is not None:
            exc_info = (type(exc), exc, exc.__traceback__)
        self._logger.log(
            level,
            event,
            exc_info=exc_info,
            extra={_EVENT_ATTR: event, _FIELDS_ATTR: _clean_fields(fields)},
            stacklevel=3,
        )

    def debug(self, event: str, /, **fields: object) -> None:
        self._log(logging.DEBUG, event, fields)

    def info(self, event: str, /, **fields: object) -> None:
        self._log(logging.INFO, event, fields)

    def warning(self, event: str, /, **fields: object) -> None:
        self._log(logging.WARNING, event, fields)

    def error(self, event: str, /, *, exc: BaseException | None = None, **fields: object) -> None:
        self._log(logging.ERROR, event, fields, exc)


def get_logger(name: str) -> Logger:
    return Logger(name)


def _json_value(value: object) -> object:
    if isinstance(value, EntityId):
        return str(value)
    if isinstance(value, Enum):
        return _json_value(value.value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, tuple | list | frozenset):
        items = [_json_value(v) for v in value]
        return sorted(items, key=str) if isinstance(value, frozenset) else items
    return value


def _exception_info(exc_type: type[BaseException], exc: BaseException) -> dict[str, Any]:
    """Exception type, cause chain types and stack frames. Never the message or locals."""
    frames = [
        {"file": f.filename, "line": f.lineno, "function": f.name}
        for f in traceback.extract_tb(exc.__traceback__)[-MAX_FRAMES:]
    ]
    chain: list[str] = []
    seen: set[int] = {id(exc)}
    nxt = exc.__cause__ or exc.__context__
    while nxt is not None and id(nxt) not in seen and len(chain) < 10:
        seen.add(id(nxt))
        chain.append(f"{type(nxt).__module__}.{type(nxt).__qualname__}")
        nxt = nxt.__cause__ or nxt.__context__
    return {
        "type": f"{exc_type.__module__}.{exc_type.__qualname__}",
        "caused_by": chain,
        "frames": frames,
    }


class JsonFormatter(logging.Formatter):
    """One JSON object per line."""

    def __init__(self, *, include_external_templates: bool = False) -> None:
        super().__init__()
        self._include_external_templates = include_external_templates

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
        }
        fields = getattr(record, _FIELDS_ATTR, None)
        if fields is not None:
            out["event"] = getattr(record, _EVENT_ATTR)
            out["fields"] = {k: _json_value(v) for k, v in fields.items()}
        else:
            # Third-party record: never its arguments; its template only in development.
            out["event"] = "external"
            if self._include_external_templates:
                template = record.msg if isinstance(record.msg, str) else type(record.msg).__name__
                out["template"] = template[:200]
        tenant = current_tenant()
        if tenant is not None:
            out["tenant_id"] = str(tenant)
        request_id = _request_id.get()
        if request_id is not None:
            out["request_id"] = request_id
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            out["exception"] = _exception_info(type(exc), exc)
        return json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=type_name)


def type_name(value: object) -> str:
    """JSON fallback: never serialize an unexpected object's contents."""
    return f"<{type(value).__name__}>"


def configure_logging(
    *, level: str = "INFO", strict: bool = True, stream: IO[str] | None = None
) -> None:
    """Install the JSON formatter on the root logger, replacing existing handlers.

    ``strict`` (development and tests) raises on unsafe values and keeps third-party message
    templates; non-strict (production) redacts unsafe values and drops third-party templates.
    """
    set_strict(strict)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter(include_external_templates=strict))
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level.upper())
    logging.captureWarnings(True)
