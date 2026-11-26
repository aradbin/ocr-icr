"""Database transactions for request handlers: tenant-scoped, with the API's query timeout."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from ocricr.api.problems import problem_response
from ocricr.core.db import tenant_transaction

QUERY_CANCELED = "57014"
"""SQLSTATE of a statement cancelled by ``statement_timeout``."""


@contextmanager
def api_transaction(engine: Engine, timeout_ms: int) -> Iterator[Connection]:
    """``tenant_transaction`` with a statement timeout shorter than the workers' (T29)."""
    with tenant_transaction(engine) as conn:
        conn.execute(
            text("SELECT set_config('statement_timeout', :ms, true)"), {"ms": str(timeout_ms)}
        )
        yield conn


@contextmanager
def transaction(request: Request) -> Iterator[Connection]:
    with api_transaction(request.app.state.engine, request.app.state.statement_timeout_ms) as conn:
        yield conn


def _sqlstate(exc: DBAPIError) -> str | None:
    orig = exc.orig
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if code is None and orig is not None and orig.args and isinstance(orig.args[0], dict):
        code = orig.args[0].get("C")  # pg8000 puts the error fields in a dict
    return code if isinstance(code, str) else None


async def _database_error(request: Request, exc: Exception) -> JSONResponse:
    """Timeouts become 503 ``query_timeout``; anything else re-raises to the 500 path. The
    exception's message is never used: PostgreSQL quotes values in it (ADR 0020)."""
    if isinstance(exc, DBAPIError) and _sqlstate(exc) == QUERY_CANCELED:
        return problem_response(503, "query_timeout", headers={"Retry-After": "5"})
    raise exc


def install(app: FastAPI) -> None:
    app.add_exception_handler(DBAPIError, _database_error)
