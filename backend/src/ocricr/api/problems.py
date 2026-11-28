"""Errors as RFC 9457 problem details with stable codes (Phase 1 plan §5.9; ADR 0037).

Nothing a client sent is ever echoed back: validation errors keep only where (field path) and what
kind of error, never the input value or the validator's message (threat T28). Unexpected errors
become a bare 500 with the request ID (``middleware``), logged as exception type and stack only.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from ocricr.core.log import current_request_id

PROBLEM_JSON: Final = "application/problem+json"
_CODE_RE: Final = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_LOC_RE: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_TYPE_RE: Final = re.compile(r"^[a-z_.]{1,64}$")
MAX_ERRORS: Final = 20

_TITLES: Final = {
    400: "Bad request",
    401: "Not authenticated",
    403: "Forbidden",
    404: "Not found",
    405: "Method not allowed",
    409: "Conflict",
    413: "Content too large",
    415: "Unsupported media type",
    422: "Invalid request",
    429: "Too many requests",
    500: "Internal error",
    503: "Not ready",
}
_HTTP_CODES: Final = {
    400: "bad_request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "content_too_large",
    415: "unsupported_media_type",
    429: "rate_limited",
    503: "not_ready",
}


class FieldError(BaseModel):
    loc: list[str | int]
    """Path to the offending input, e.g. ``["query", "limit"]``. Names a client invented (such as
    unknown JSON keys) are replaced by ``"*"``."""
    type: str
    """Pydantic error type, e.g. ``int_parsing``, ``missing``, ``extra_forbidden``."""


class Problem(BaseModel):
    type: str = Field(examples=["urn:ocricr:problem:not_found"])
    title: str
    status: int
    code: str
    """Stable, machine-readable error code; clients branch on this, not on the title."""
    request_id: str | None = None
    errors: list[FieldError] | None = None


class ApiError(Exception):
    """Raise from routes and dependencies; ``code`` is a constant, never built from input."""

    def __init__(
        self,
        status: int,
        code: str,
        *,
        headers: dict[str, str] | None = None,
        errors: Sequence[FieldError] | None = None,
    ) -> None:
        if not _CODE_RE.fullmatch(code):
            raise ValueError("problem codes are snake_case constants")
        if errors and not all(_CODE_RE.fullmatch(e.type) for e in errors):
            raise ValueError("error types are snake_case constants")
        super().__init__(code)
        self.status, self.code, self.headers = status, code, headers or {}
        self.errors = errors


def problem_response(
    status: int,
    code: str,
    *,
    errors: Sequence[FieldError] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = Problem(
        type=f"urn:ocricr:problem:{code}",
        title=_TITLES.get(status, "Error"),
        status=status,
        code=code,
        request_id=current_request_id(),
        errors=list(errors) if errors is not None else None,
    )
    return JSONResponse(
        body.model_dump(exclude_none=True),
        status_code=status,
        media_type=PROBLEM_JSON,
        headers=headers,
    )


def _safe_loc(loc: Sequence[object]) -> list[str | int]:
    out: list[str | int] = []
    for part in loc:
        index = isinstance(part, int) and not isinstance(part, bool)
        if index or (isinstance(part, str) and _LOC_RE.fullmatch(part)):
            out.append(part)  # type: ignore[arg-type]
        else:
            out.append("*")
    return out


def field_errors(exc: RequestValidationError) -> list[FieldError]:
    errors = []
    for error in exc.errors()[:MAX_ERRORS]:
        kind = error.get("type")
        errors.append(
            FieldError(
                loc=_safe_loc(error.get("loc", ())),
                type=kind if isinstance(kind, str) and _TYPE_RE.fullmatch(kind) else "invalid",
            )
        )
    return errors


async def _api_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)  # noqa: S101 - registered for ApiError only
    return problem_response(exc.status, exc.code, errors=exc.errors, headers=exc.headers)


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101 - registered for it only
    return problem_response(422, "invalid_request", errors=field_errors(exc))


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101 - registered for it only
    status = exc.status_code if exc.status_code in _HTTP_CODES else 400
    headers = {"Allow": exc.headers["Allow"]} if exc.headers and "Allow" in exc.headers else None
    return problem_response(status, _HTTP_CODES[status], headers=headers)


def install(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    # Unexpected exceptions: ``middleware.RequestContext`` (it keeps the request ID).
