"""Export destinations (Phase 1 plan §5.15, §5.12; ADR 0032).

A destination says where verified documents go and in which format: a file-drop folder below
``<drop_root>/<tenant id>/`` (webhooks follow in step 17b). Nothing is exported until a
destination exists, and destinations are created, changed and disabled only through change
requests, proposed and approved by two config admins (T40). The configuration holds only the
folder below the tenant's own directory, so no tenant can write into another tenant's folders.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import Connection, Engine, select, update

from ocricr.admin.changes import ChangeError
from ocricr.admin.tables import admin_export_destinations, admin_form_definitions
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import ChangeRequestId, DestinationId, TenantId
from ocricr.core.permissions import Permission
from ocricr.core.schemas.formdef import parse_form_definition
from ocricr.core.tenancy import require_tenant, tenant_scope

MAX_DEPTH: Final = 4
MAX_COLUMNS: Final = 200
_SEGMENT: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_FIELD: Final = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def check_drop_folder(folder: str) -> str:
    """A relative folder of 1-4 plain segments; no ``..``, hidden or empty segments."""
    parts = folder.split("/")
    if not 1 <= len(parts) <= MAX_DEPTH or not all(_SEGMENT.fullmatch(p) for p in parts):
        raise ValueError("folder must be 1-4 segments of letters, digits, '.', '_' or '-'")
    return folder


def _nested(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


class DestinationSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")
    kind: Literal["file_drop"] = "file_drop"
    format: Literal["json", "csv"] = "json"
    """``json``: the canonical document result; ``csv``: one row of final values per document."""
    form_id: str | None = Field(default=None, max_length=64, pattern=r"^[a-z][a-z0-9_.\-]*$")
    """Only documents of this form; every form if None."""
    required: bool = True
    """A document becomes ``exported`` once every required destination has it."""
    folder: str | None = Field(default=None, min_length=1, max_length=255)
    """File drop: below the tenant's directory, e.g. ``cbs/aof``."""
    csv_columns: tuple[str, ...] = Field(default=(), max_length=MAX_COLUMNS)
    """CSV: Form Definition field names, in order; every field in form order if empty."""
    csv_dialect: Literal["plain", "excel"] = "plain"
    """``excel`` adds a byte-order mark and neutralizes cells that start like a formula."""

    @field_validator("folder")
    @classmethod
    def _folder(cls, value: str | None) -> str | None:
        return None if value is None else check_drop_folder(value)

    @field_validator("csv_columns")
    @classmethod
    def _columns(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not all(_FIELD.fullmatch(c) for c in value):
            raise ValueError("csv columns must be field names")
        if len(set(value)) != len(value):
            raise ValueError("csv columns must be unique")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.folder is None:  # the only kind so far: file drop
            raise ValueError("file-drop destinations need a folder")
        if self.format != "csv" and (self.csv_columns or self.csv_dialect != "plain"):
            raise ValueError("csv settings apply to the csv format only")
        if self.csv_columns and self.form_id is None:
            raise ValueError("csv columns need a form_id: they name that form's fields")
        return self


class DestinationChange(DestinationSpec):
    destination_id: str = Field(pattern=r"^dst_[0-9a-f]{32}$")


class DestinationRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    destination_id: str = Field(pattern=r"^dst_[0-9a-f]{32}$")


@dataclass(frozen=True, slots=True)
class DestinationView:
    destination_id: DestinationId
    name: str
    kind: str
    format: str
    form_id: str | None
    required: bool
    folder: str | None
    csv_columns: tuple[str, ...]
    csv_dialect: str
    status: str
    created_at: datetime
    updated_at: datetime


def _view(row: Any) -> DestinationView:
    return DestinationView(
        row.id,
        row.name,
        row.kind,
        row.format,
        row.form_id,
        row.required,
        row.folder,
        tuple(row.csv_columns),
        row.csv_dialect,
        row.status,
        row.created_at,
        row.updated_at,
    )


class DestinationRegistry:
    """Reads destinations. Implements ``export``'s ``Destinations`` for the worker."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def all(self, tenant: TenantId) -> list[DestinationView]:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            return self.listed(conn)

    @staticmethod
    def listed(conn: Connection) -> list[DestinationView]:
        rows = conn.execute(
            select(admin_export_destinations).order_by(
                admin_export_destinations.c.status, admin_export_destinations.c.name
            )
        ).all()
        return [_view(r) for r in rows]

    @staticmethod
    def for_form(conn: Connection, form_id: str | None) -> list[DestinationView]:
        """Active destinations for documents of ``form_id``, in a stable order."""
        d = admin_export_destinations
        query = select(d).where(d.c.status == "active").order_by(d.c.id)
        if form_id is None:
            query = query.where(d.c.form_id.is_(None))
        else:
            query = query.where(d.c.form_id.is_(None) | (d.c.form_id == form_id))
        return [_view(r) for r in conn.execute(query).all()]

    @staticmethod
    def get(conn: Connection, destination_id: DestinationId) -> DestinationView | None:
        row = conn.execute(
            select(admin_export_destinations).where(
                admin_export_destinations.c.id == destination_id
            )
        ).one_or_none()
        return None if row is None else _view(row)


# ---------------------------------------------------------------- change types


def _settings(spec: DestinationSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "kind": spec.kind,
        "format": spec.format,
        "form_id": spec.form_id,
        "required": spec.required,
        "folder": spec.folder,
        "csv_columns": list(spec.csv_columns),
        "csv_dialect": spec.csv_dialect,
    }


def _state(conn: Connection) -> str:
    rows = conn.execute(
        select(admin_export_destinations).order_by(admin_export_destinations.c.id)
    ).all()
    text = "\n".join(
        "\t".join(
            str(v)
            for v in (
                r.id,
                r.name,
                r.kind,
                r.format,
                r.form_id,
                r.required,
                r.folder,
                ",".join(r.csv_columns),
                r.csv_dialect,
                r.status,
            )
        )
        for r in rows
    )
    return hashlib.sha256(text.encode()).hexdigest()


def _published_fields(conn: Connection, form_id: str) -> set[str] | None:
    """Field names of the form's published versions; None if none is published."""
    rows = conn.execute(
        select(admin_form_definitions.c.definition_yaml).where(
            admin_form_definitions.c.form_id == form_id,
            admin_form_definitions.c.status == "published",
        )
    ).all()
    if not rows:
        return None
    return {f.name for r in rows for f in parse_form_definition(r.definition_yaml).fields}


def _check_spec(conn: Connection, spec: DestinationSpec, own: DestinationId | None) -> None:
    d = admin_export_destinations
    others = conn.execute(
        select(d.c.name, d.c.kind, d.c.folder).where(
            d.c.status == "active", *([d.c.id != own] if own is not None else [])
        )
    ).all()
    if any(o.name == spec.name for o in others):
        raise ChangeError(422, "destination_name_taken")
    if spec.folder is not None and any(
        o.folder is not None and _nested(o.folder.lower(), spec.folder.lower()) for o in others
    ):
        raise ChangeError(422, "destination_folder_overlaps")
    if spec.form_id is not None:
        fields = _published_fields(conn, spec.form_id)
        if fields is None:
            raise ChangeError(422, "form_unknown")
        if not set(spec.csv_columns) <= fields:
            raise ChangeError(422, "csv_column_unknown")


def _active(conn: Connection, destination_id: str) -> Any:
    row = conn.execute(
        select(admin_export_destinations).where(
            admin_export_destinations.c.id == DestinationId.parse(destination_id)
        )
    ).one_or_none()
    if row is None or row.status != "active":
        raise ChangeError(422, "destination_not_active")
    return row


def _payload[T: BaseModel](payload: BaseModel, model: type[T]) -> T:
    if not isinstance(payload, model):
        raise ChangeError(422, "payload_invalid")
    return payload


class _DestinationKind:
    propose_permission: Permission = Permission.CONFIG_PROPOSE
    approve_permission: Permission = Permission.CONFIG_APPROVE

    def fingerprint(self, conn: Connection, payload: BaseModel) -> str:
        return _state(conn)


class DestinationCreateChange(_DestinationKind):
    name: str = "destination_create"
    payload_model: type[BaseModel] = DestinationSpec

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        spec = _payload(payload, DestinationSpec)
        _check_spec(conn, spec, None)
        return {"create": _settings(spec)}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        spec = _payload(payload, DestinationSpec)
        conn.execute(
            admin_export_destinations.insert().values(
                id=DestinationId.new(),
                tenant_id=require_tenant(),
                status="active",
                changed_by=change_id,
                created_at=now,
                updated_at=now,
                **_settings(spec),
            )
        )


class DestinationUpdateChange(_DestinationKind):
    """Deliveries already made keep their receipts; later ones use the new settings."""

    name: str = "destination_update"
    payload_model: type[BaseModel] = DestinationChange

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        change = _payload(payload, DestinationChange)
        row = _active(conn, change.destination_id)
        if row.kind != change.kind:
            raise ChangeError(422, "destination_kind_fixed")
        _check_spec(conn, change, row.id)
        after = _settings(change)
        before = {k: getattr(row, k) for k in after}
        before["csv_columns"] = list(before["csv_columns"])
        changed = {k: {"from": before[k], "to": v} for k, v in after.items() if before[k] != v}
        if not changed:
            raise ChangeError(422, "nothing_to_change")
        return {"update": {"destination_id": change.destination_id, "changes": changed}}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        change = _payload(payload, DestinationChange)
        row = _active(conn, change.destination_id)
        conn.execute(
            update(admin_export_destinations)
            .where(admin_export_destinations.c.id == row.id)
            .values(
                changed_by=change_id,
                updated_at=now,
                **{k: v for k, v in _settings(change).items() if k != "kind"},  # kind is fixed
            )
        )


class DestinationDisableChange(_DestinationKind):
    """Stops new deliveries; ones not yet made are cancelled when their job next runs.
    Documents that were waiting only for this destination stay ``verified``, for a bulk export
    to deliver later."""

    name: str = "destination_disable"
    payload_model: type[BaseModel] = DestinationRef

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        ref = _payload(payload, DestinationRef)
        _active(conn, ref.destination_id)
        return {"disable": {"destination_id": ref.destination_id}}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        ref = _payload(payload, DestinationRef)
        row = _active(conn, ref.destination_id)
        conn.execute(
            update(admin_export_destinations)
            .where(admin_export_destinations.c.id == row.id)
            .values(status="disabled", changed_by=change_id, updated_at=now)
        )
