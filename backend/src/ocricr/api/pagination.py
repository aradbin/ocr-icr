"""Cursor pagination (Phase 1 plan §5.9, threat T29; ADR 0037).

Keyset pagination: a list is ordered by a unique key (typically creation time, then ID) and the
cursor holds the last key returned. Pages stay fast and stable while rows are added. The cursor is
opaque to clients but not secret: it holds only sort keys, and every query is tenant-scoped, so a
forged cursor can only skip around the caller's own data. It is still parsed strictly.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable, Sequence
from typing import Annotated, Final

from fastapi import Query, Request
from pydantic import BaseModel

from ocricr.api.problems import ApiError

MAX_CURSOR: Final = 512
"""Characters; real cursors are far shorter."""
DEFAULT_LIMIT: Final = 50

type Key = tuple[str | int, ...]


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None
    """Pass as ``cursor`` for the next page; null on the last page."""


def encode_cursor(key: Key) -> str:
    raw = json.dumps({"v": 1, "k": list(key)}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def decode_cursor(cursor: str) -> Key:
    """The key in a cursor, or 400 ``invalid_cursor`` for anything malformed."""
    try:
        if len(cursor) > MAX_CURSOR:
            raise ValueError
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != {"v", "k"} or data["v"] != 1:
            raise ValueError
        key = data["k"]
        if not isinstance(key, list) or not 1 <= len(key) <= 4:
            raise ValueError
        if not all(type(part) in (str, int) and len(str(part)) <= 128 for part in key):
            raise ValueError
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise ApiError(400, "invalid_cursor") from None
    return tuple(key)


class PageParams:
    def __init__(self, limit: int, key: Key | None) -> None:
        self.limit, self.after = limit, key

    def page[T](self, rows: Sequence[T], key: Callable[[T], Key]) -> Page[T]:
        """Build the page from up to ``limit + 1`` rows fetched after ``self.after``."""
        items = list(rows[: self.limit])
        more = len(rows) > self.limit
        return Page[T](items=items, next_cursor=encode_cursor(key(items[-1])) if more else None)


def page_params(
    request: Request,
    limit: Annotated[int | None, Query(ge=1, le=1000)] = None,
    cursor: Annotated[str | None, Query(max_length=MAX_CURSOR)] = None,
) -> PageParams:
    """Dependency for list routes: ``limit`` defaults to 50 and may not exceed
    ``api.max_page_size``."""
    largest: int = request.app.state.max_page_size
    if limit is None:
        limit = min(DEFAULT_LIMIT, largest)
    elif limit > largest:
        raise ApiError(400, "page_too_large")
    return PageParams(limit, decode_cursor(cursor) if cursor is not None else None)
