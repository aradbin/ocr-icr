"""The Forms list: where every form is (ADR 0047).

- ``GET /documents`` and ``GET /documents/stages`` (``queue.manage``): every form of the tenant,
  newest first, by stage or by number; and how many are in each stage with work left.
- ``GET /documents/mine`` and ``GET /documents/mine/stages`` (``batch.upload``): the same, for the
  forms from the caller's own batches.

Rows hold a number, a form type, a stage and counts: no values and no names.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from ocricr.api.pagination import Page, PageParams, page_params
from ocricr.api.problems import ApiError
from ocricr.api.security import Principal, requires
from ocricr.core.ids import EntityId
from ocricr.core.permissions import Permission
from ocricr.review.api import Following, Stage

router = APIRouter(prefix="/documents", tags=["documents"])

MAX_NUMBER: Final = 2**53 - 1
"""The largest whole number every JSON client reads exactly."""


class FormRowOut(BaseModel):
    id: str
    number: int
    """What people call the form: 1, 2, ... in the order forms were read."""
    form_id: str | None
    title: str | None
    title_bn: str | None
    created_at: datetime
    updated_at: datetime
    stage: Stage
    done: int | None
    total: int | None
    """Values done of those this stage has; for ``settle``, ``total`` values are left."""
    reason: str | None
    sent: bool


class StageCountOut(BaseModel):
    stage: Stage
    count: int


StageFilter = Annotated[Stage | None, Query()]
NumberFilter = Annotated[int | None, Query(ge=1, le=MAX_NUMBER)]


def _following(request: Request) -> Following:
    following: Following | None = request.app.state.following
    if following is None:
        raise ApiError(503, "not_ready")
    return following


def _after(params: PageParams) -> int | None:
    if params.after is None:
        return None
    number = params.after[0]
    if len(params.after) != 1 or not isinstance(number, int) or not 1 <= number <= MAX_NUMBER:
        raise ApiError(400, "invalid_cursor")
    return number


def _forms(
    request: Request,
    principal: Principal,
    owner: EntityId | None,
    params: PageParams,
    stage: Stage | None,
    number: int | None,
) -> Page[FormRowOut]:
    rows = _following(request).forms(
        principal.tenant,
        owner=owner,
        stage=stage,
        number=number,
        after=_after(params),
        limit=params.limit + 1,
    )
    items = [
        FormRowOut(
            id=str(r.document_id),
            number=r.number,
            form_id=r.form_id,
            title=r.title,
            title_bn=r.title_bn,
            created_at=r.created_at,
            updated_at=r.updated_at,
            stage=r.stage,
            done=r.done,
            total=r.total,
            reason=r.reason,
            sent=r.sent,
        )
        for r in rows
    ]
    return params.page(items, lambda f: (f.number,))


def _stages(request: Request, principal: Principal, owner: EntityId | None) -> list[StageCountOut]:
    counts = _following(request).counts(principal.tenant, owner=owner)
    return [StageCountOut(stage=stage, count=count) for stage, count in counts.items()]


@router.get("")
def list_forms(
    request: Request,
    principal: Annotated[Principal, requires(Permission.QUEUE_MANAGE)],
    params: Annotated[PageParams, Depends(page_params)],
    stage: StageFilter = None,
    number: NumberFilter = None,
) -> Page[FormRowOut]:
    """Every form, newest first."""
    return _forms(request, principal, None, params, stage, number)


@router.get("/stages")
def form_stages(
    request: Request, principal: Annotated[Principal, requires(Permission.QUEUE_MANAGE)]
) -> list[StageCountOut]:
    """How many forms are in each stage with work left."""
    return _stages(request, principal, None)


@router.get("/mine")
def list_my_forms(
    request: Request,
    principal: Annotated[Principal, requires(Permission.BATCH_UPLOAD)],
    params: Annotated[PageParams, Depends(page_params)],
    stage: StageFilter = None,
    number: NumberFilter = None,
) -> Page[FormRowOut]:
    """The forms from the caller's own batches, newest first."""
    return _forms(request, principal, principal.subject, params, stage, number)


@router.get("/mine/stages")
def my_form_stages(
    request: Request, principal: Annotated[Principal, requires(Permission.BATCH_UPLOAD)]
) -> list[StageCountOut]:
    """How many of the caller's own forms are in each stage with work left."""
    return _stages(request, principal, principal.subject)
