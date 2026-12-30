"""Review API: field-mode keying and adjudication (Phase 1 plan §5.14; ADR 0030).

- ``POST /review/tasks/next`` leases up to three key tasks (``task.work``);
  ``POST /review/adjudications/next`` up to three adjudications (``task.adjudicate``).
- ``GET /review/tasks/{id}`` gives the field and its keying rules (and, for an adjudication, the
  two blind keys); ``GET /review/tasks/{id}/crop`` the crop image. Both only for the task's holder;
  each view of content is audited.
- ``POST /review/tasks/{id}`` and ``POST /review/adjudications/{id}`` submit a value or a mark;
  ``.../skip`` and ``.../wrong-crop`` hand it back or flag the document.

Refusals are constant codes. Unconfirmed validator warnings come back as 422
``warnings_unconfirmed`` with one ``errors`` entry per warning (its ``type`` is the validator name);
the client shows them and submits again with ``confirmed_warnings``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ocricr.api.problems import ApiError, FieldError
from ocricr.api.security import Principal, requires
from ocricr.core.ids import TaskId, UserId
from ocricr.core.permissions import Permission
from ocricr.core.schemas.common import LocalizedText
from ocricr.core.schemas.formdef import RadioGroupSpec
from ocricr.pipeline.api import CardState
from ocricr.review.api import (
    DocumentDetail,
    DocumentViews,
    ReviewError,
    ReviewService,
    Submission,
    TaskDetail,
    TaskView,
)
from ocricr.validation.api import InputKind, Mark

router = APIRouter(prefix="/review", tags=["review"])

MAX_DURATION_MS = 3_600_000


class TaskOut(BaseModel):
    id: str
    kind: Literal["key", "adjudicate"]
    document_id: str
    field_name: str
    field_type: str
    lease_expires_at: datetime


class OptionOut(BaseModel):
    value: str
    label: str
    label_bn: str | None


class RulesOut(BaseModel):
    kind: InputKind
    pattern: str | None
    """A regular expression the whole text input must match (text and dates)."""
    max_length: int | None
    uppercase: bool
    options: list[OptionOut]


class KeyedOut(BaseModel):
    value: str | bool | None
    mark: Mark | None


class CardOut(BaseModel):
    state: CardState
    """``read``: the card states the value. ``conflict``: its print and barcode disagree.
    ``unreadable``: this value could not be read. ``unmatched``: there are cards, but it isn't
    clear whose. ``not_found``: no card could be read on the pages behind the form."""
    offered: bool
    """Whether ``proposal`` is the card's value."""
    image: bool
    """Whether ``/review/tasks/{id}/card`` has a picture of that part of the card."""


class TaskDetailOut(TaskOut):
    form_id: str
    form_version: str
    label: str
    label_bn: str | None
    required: bool
    rules: RulesOut
    keyed: list[KeyedOut]
    """For an adjudication: the two blind keys. Empty for key tasks."""
    proposal: str | bool | None
    """What the machine read, to check against the crop. Null if it read nothing, and always for the
    other blind key or an adjudication."""
    card: CardOut | None
    """What an identity card behind the form says about this field. Null if the field isn't on
    cards or nothing is attached, and always for the other blind key or an adjudication."""


class SubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str | bool | None = Field(default=None)
    mark: Mark | None = None
    confirmed_warnings: list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")]] = Field(
        default_factory=list, max_length=16
    )
    duration_ms: int | None = Field(default=None, ge=0, le=MAX_DURATION_MS)
    """Active handling time measured by the client, idle periods over 60 s excluded."""


class OutcomeOut(BaseModel):
    field_state: str
    document_status: str
    warnings: list[str]
    """Validator warnings the operator confirmed for this value."""


def _service(request: Request) -> ReviewService:
    service: ReviewService | None = request.app.state.review
    if service is None:
        raise ApiError(503, "not_ready")
    return service


def _user(principal: Principal) -> UserId:
    if not isinstance(principal.subject, UserId):
        raise ApiError(403, "forbidden")
    return principal.subject


def _task_id(text: str) -> TaskId:
    try:
        return TaskId.parse(text)
    except ValueError:
        raise ApiError(404, "not_found") from None


def _raise(exc: ReviewError) -> ApiError:
    errors = [FieldError(loc=["body", "confirmed_warnings"], type=d) for d in exc.details]
    return ApiError(exc.status, exc.code, errors=errors or None)


def _task_out(view: TaskView) -> TaskOut:
    return TaskOut(
        id=str(view.task_id),
        kind="adjudicate" if view.kind == "adjudicate" else "key",
        document_id=str(view.document_id),
        field_name=view.field_name,
        field_type=view.field_type,
        lease_expires_at=view.lease_expires_at,
    )


def _detail_out(detail: TaskDetail) -> TaskDetailOut:
    field, rules = detail.field, detail.rules
    labels: dict[str, LocalizedText] = {}
    if isinstance(field.spec, RadioGroupSpec):
        labels = {o.value: o.label for o in field.spec.options}
    return TaskDetailOut(
        **_task_out(detail.task).model_dump(),
        form_id=detail.form_id,
        form_version=detail.form_version,
        label=field.label.en,
        label_bn=field.label.bn,
        required=field.required,
        rules=RulesOut(
            kind=rules.kind,
            pattern=rules.pattern,
            max_length=rules.max_length,
            uppercase=rules.uppercase,
            options=[
                OptionOut(
                    value=o,
                    label=labels[o].en if o in labels else o,
                    label_bn=labels[o].bn if o in labels else None,
                )
                for o in rules.options
            ],
        ),
        keyed=[KeyedOut(value=k.written, mark=k.mark) for k in detail.keyed],
        proposal=detail.proposal,
        card=None
        if detail.card is None
        else CardOut(state=detail.card.state, offered=detail.card.offered, image=detail.card.image),
    )


def _submit(
    request: Request, principal: Principal, task_id: str, body: SubmitIn, kind: str
) -> OutcomeOut:
    submission = Submission(
        value=body.value,
        mark=body.mark,
        confirmed_warnings=tuple(body.confirmed_warnings),
        duration_ms=body.duration_ms,
    )
    try:
        outcome = _service(request).submit(
            principal.tenant, _user(principal), _task_id(task_id), submission, kind
        )
    except ReviewError as exc:
        raise _raise(exc) from None
    return OutcomeOut(
        field_state=outcome.field_state.value,
        document_status=outcome.document_status,
        warnings=list(outcome.warnings),
    )


@router.post("/tasks/next")
def next_tasks(
    request: Request, principal: Annotated[Principal, requires(Permission.TASK_WORK)]
) -> list[TaskOut]:
    """The key tasks leased to you, topped up to three (field mode pre-fetch)."""
    views = _service(request).next_tasks(principal.tenant, _user(principal), "key")
    return [_task_out(v) for v in views]


@router.post("/adjudications/next")
def next_adjudications(
    request: Request, principal: Annotated[Principal, requires(Permission.TASK_ADJUDICATE)]
) -> list[TaskOut]:
    """Mismatches to decide, leased to you; never one whose values you keyed."""
    views = _service(request).next_tasks(principal.tenant, _user(principal), "adjudicate")
    return [_task_out(v) for v in views]


@router.get("/tasks/{task_id}")
def get_task(
    request: Request,
    task_id: str,
    principal: Annotated[Principal, requires(Permission.TASK_WORK)],
) -> TaskDetailOut:
    try:
        detail = _service(request).task(principal.tenant, _user(principal), _task_id(task_id))
    except ReviewError as exc:
        raise _raise(exc) from None
    return _detail_out(detail)


@router.get(
    "/tasks/{task_id}/crop",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}, "description": "The field's crop"}},
)
def get_crop(
    request: Request,
    task_id: str,
    principal: Annotated[Principal, requires(Permission.TASK_WORK)],
) -> Response:
    try:
        image = _service(request).crop(principal.tenant, _user(principal), _task_id(task_id))
    except ReviewError as exc:
        raise _raise(exc) from None
    return Response(image, media_type="image/png")


@router.get(
    "/tasks/{task_id}/card",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}, "description": "Part of the identity card"}},
)
def get_card(
    request: Request,
    task_id: str,
    principal: Annotated[Principal, requires(Permission.TASK_WORK)],
) -> Response:
    """The part of the card that states the field's value, without the holder's photo (audited)."""
    try:
        image = _service(request).card_strip(principal.tenant, _user(principal), _task_id(task_id))
    except ReviewError as exc:
        raise _raise(exc) from None
    return Response(image, media_type="image/png")


class FormFieldOut(BaseModel):
    name: str
    label: str
    label_bn: str | None
    page: int
    region: list[float]
    """x, y, width, height in mm on the template page."""
    state: Literal["open", "done", "skipped"]


class KeyingPageOut(BaseModel):
    number: int
    width_px: int
    height_px: int
    homography: list[float] | None
    """Template millimetres to page pixels, row-major 3x3."""


class KeyingFormOut(BaseModel):
    document_id: str
    number: int
    second: bool
    """Whether this person is the second, blind keyer: ``fields`` are then only the ones that two
    people key."""
    fields: list[FormFieldOut]
    pages: list[KeyingPageOut]


@router.get("/tasks/{task_id}/form")
def get_form(
    request: Request,
    task_id: str,
    principal: Annotated[Principal, requires(Permission.TASK_WORK)],
) -> KeyingFormOut:
    """The form around a key task you hold: its fields and pages, never a value (audited)."""
    try:
        form = _documents(request).form_for_task(
            principal.tenant, _user(principal), _task_id(task_id)
        )
    except ReviewError as exc:
        raise _raise(exc) from None
    return KeyingFormOut(
        document_id=str(form.document_id),
        number=form.number,
        second=form.slot == 2,
        fields=[FormFieldOut.model_validate(f, from_attributes=True) for f in form.fields],
        pages=[
            KeyingPageOut(
                number=p.form_page,
                width_px=p.width_px,
                height_px=p.height_px,
                homography=None if p.homography is None else list(p.homography),
            )
            for p in form.pages
            if p.form_page is not None
        ],
    )


@router.get(
    "/tasks/{task_id}/form/pages/{number}",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}, "description": "A page of the form"}},
)
def get_form_page(
    request: Request,
    task_id: str,
    number: Annotated[int, Path(ge=1, le=50)],
    principal: Annotated[Principal, requires(Permission.TASK_WORK)],
) -> Response:
    """One page of the form around a key task you hold (audited)."""
    try:
        image = _documents(request).form_page_for_task(
            principal.tenant, _user(principal), _task_id(task_id), number
        )
    except ReviewError as exc:
        raise _raise(exc) from None
    return Response(image, media_type="image/png")


@router.post("/tasks/{task_id}")
def submit_key(
    request: Request,
    task_id: str,
    body: SubmitIn,
    principal: Annotated[Principal, requires(Permission.TASK_WORK)],
) -> OutcomeOut:
    return _submit(request, principal, task_id, body, "key")


@router.post("/adjudications/{task_id}")
def submit_adjudication(
    request: Request,
    task_id: str,
    body: SubmitIn,
    principal: Annotated[Principal, requires(Permission.TASK_ADJUDICATE)],
) -> OutcomeOut:
    return _submit(request, principal, task_id, body, "adjudicate")


@router.post("/tasks/{task_id}/skip", status_code=204)
def skip_task(
    request: Request,
    task_id: str,
    principal: Annotated[Principal, requires(Permission.TASK_WORK)],
) -> Response:
    """Hand the task back for someone else; it is not offered to you again."""
    try:
        _service(request).skip(principal.tenant, _user(principal), _task_id(task_id))
    except ReviewError as exc:
        raise _raise(exc) from None
    return Response(status_code=204)


@router.post("/tasks/{task_id}/wrong-crop", status_code=204)
def wrong_crop(
    request: Request,
    task_id: str,
    principal: Annotated[Principal, requires(Permission.TASK_WORK)],
) -> Response:
    """The crop doesn't show the field: the document goes to the supervisors' exception queue."""
    try:
        _service(request).wrong_crop(principal.tenant, _user(principal), _task_id(task_id))
    except ReviewError as exc:
        raise _raise(exc) from None
    return Response(status_code=204)


# ---------------------------------------------------------------- document mode, undo (16c)


class DocumentFieldOut(BaseModel):
    name: str
    label: str
    label_bn: str | None
    page: int
    region: list[float]
    """x, y, width, height in mm on the template page."""
    type: str
    required: bool
    pii: str
    state: str
    value: str | bool | None
    """Final value as written; masked for masked classes (``masked``); null until final."""
    masked: bool
    mark: str | None
    produced_by: str | None
    decided: Literal["one", "agreed", "settled"] | None
    """How the final value came to be: one person, two who agreed, or a senior who settled it."""
    reading: Literal["right", "wrong"] | None
    """Whether the computer had read the final value right; null if it read none."""
    warnings: list[str]
    round: int


class DocumentPageOut(BaseModel):
    id: str
    form_page: int | None
    width_px: int
    height_px: int
    homography: list[float] | None
    """Template millimetres to page pixels (the page image), row-major 3x3; to draw field
    regions on the page. Null until the page is aligned."""


class DocumentOut(BaseModel):
    id: str
    number: int
    """What people call the form (ADR 0047)."""
    form_id: str
    form_version: str
    state: str
    review_status: str | None
    reason: str | None
    warnings: list[str]
    fields: list[DocumentFieldOut]
    pages: list[DocumentPageOut]


def document_out(detail: DocumentDetail) -> DocumentOut:
    return DocumentOut(
        id=str(detail.document_id),
        number=detail.number,
        form_id=detail.form_id,
        form_version=detail.form_version,
        state=detail.state,
        review_status=detail.review_status,
        reason=detail.reason,
        warnings=list(detail.warnings),
        fields=[
            DocumentFieldOut(
                name=f.name,
                label=f.label,
                label_bn=f.label_bn,
                page=f.page,
                region=list(f.region),
                type=f.type,
                required=f.required,
                pii=f.pii,
                state=f.state,
                value=f.value,
                masked=f.masked,
                mark=f.mark,
                produced_by=f.produced_by,
                decided=cast(Any, f.decided),
                reading=cast(Any, f.reading),
                warnings=list(f.warnings),
                round=f.round,
            )
            for f in detail.fields
        ],
        pages=[
            DocumentPageOut(
                id=str(p.page_id),
                form_page=p.form_page,
                width_px=p.width_px,
                height_px=p.height_px,
                homography=None if p.homography is None else list(p.homography),
            )
            for p in detail.pages
        ],
    )


def _documents(request: Request) -> DocumentViews:
    views: DocumentViews | None = request.app.state.documents
    if views is None:
        raise ApiError(503, "not_ready")
    return views


@router.get("/tasks/{task_id}/document")
def task_document(
    request: Request,
    task_id: str,
    principal: Annotated[Principal, requires(Permission.TASK_ADJUDICATE)],
) -> DocumentOut:
    """Document mode for the holder of an adjudication task (values masked by class)."""
    try:
        detail = _documents(request).for_task(principal.tenant, _user(principal), _task_id(task_id))
    except ReviewError as exc:
        raise _raise(exc) from None
    return document_out(detail)


@router.get(
    "/tasks/{task_id}/page",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}, "description": "The field's page"}},
)
def task_page(
    request: Request,
    task_id: str,
    principal: Annotated[Principal, requires(Permission.TASK_ADJUDICATE)],
) -> Response:
    """The page of the field being adjudicated, to see it in context (audited)."""
    try:
        image = _documents(request).page_for_task(
            principal.tenant, _user(principal), _task_id(task_id)
        )
    except ReviewError as exc:
        raise _raise(exc) from None
    return Response(image, media_type="image/png")


@router.post("/tasks/{task_id}/correct")
def correct(
    request: Request,
    task_id: str,
    body: SubmitIn,
    principal: Annotated[Principal, requires(Permission.TASK_WORK)],
) -> OutcomeOut:
    """Correct your own submitted key within 30 seconds, while nothing depends on it yet."""
    submission = Submission(
        value=body.value,
        mark=body.mark,
        confirmed_warnings=tuple(body.confirmed_warnings),
        duration_ms=body.duration_ms,
    )
    try:
        outcome = _service(request).correct(
            principal.tenant, _user(principal), _task_id(task_id), submission
        )
    except ReviewError as exc:
        raise _raise(exc) from None
    return OutcomeOut(
        field_state=outcome.field_state.value,
        document_status=outcome.document_status,
        warnings=list(outcome.warnings),
    )
