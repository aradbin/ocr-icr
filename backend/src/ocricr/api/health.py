"""Liveness and readiness probes, outside ``/api/v1`` and without authentication."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from ocricr.api.problems import ApiError, Problem
from ocricr.api.security import public
from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr

log = get_logger(__name__)

router = APIRouter(tags=["health"])

type ReadinessChecks = Mapping[str, Callable[[], None]]
"""Named checks that raise when a dependency (database, storage) is unavailable."""


class Health(BaseModel):
    status: Literal["ok"]


@router.get("/healthz", dependencies=[public()])
def healthz() -> Health:
    """The process is up. Never touches dependencies, so a slow database can't kill pods."""
    return Health(status="ok")


@router.get(
    "/readyz",
    dependencies=[public()],
    responses={503: {"model": Problem, "content": {"application/problem+json": {}}}},
)
async def readyz(request: Request) -> Health:
    """Dependencies answer; the node can take traffic."""
    checks: ReadinessChecks = request.app.state.readiness
    for name, check in checks.items():
        try:
            await run_in_threadpool(check)
        except Exception as exc:  # noqa: BLE001 - any failure means not ready
            log.warning("api.not_ready", check=SafeStr(name), error=SafeStr(type(exc).__name__))
            raise ApiError(503, "not_ready") from None
    return Health(status="ok")
