"""Ingestion sources: watched folders (Phase 1 plan §5.4, §5.12; ADR 0039).

A source is a folder below ``<watch_root>/<tenant id>/``: the configuration holds only the part
under the tenant's own directory, so no tenant can point a source at another tenant's files, and
no path from the API reaches the filesystem unchecked. Sources are created, changed and disabled
only through change requests, proposed and approved by two config admins.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Connection, Engine, select, update

from ocricr.admin.changes import ChangeError
from ocricr.admin.tables import admin_form_definitions, admin_ingestion_sources
from ocricr.core.db import system_transaction, tenant_transaction
from ocricr.core.ids import ChangeRequestId, SourceId, TenantId
from ocricr.core.permissions import Permission
from ocricr.core.tables import core_tenants
from ocricr.core.tenancy import require_tenant, tenant_scope
from ocricr.ingestion.api import WATCH_SUBFOLDERS, WatchedFolder

MAX_DEPTH: Final = 4
_SEGMENT: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def check_folder(folder: str) -> str:
    """A relative folder of 1-4 plain segments; no ``..``, hidden or reserved names."""
    parts = folder.split("/")
    if not 1 <= len(parts) <= MAX_DEPTH or not all(_SEGMENT.fullmatch(p) for p in parts):
        raise ValueError("folder must be 1-4 segments of letters, digits, '.', '_' or '-'")
    if any(p.lower() in WATCH_SUBFOLDERS for p in parts):
        raise ValueError("processing, done and failed are reserved folder names")
    return folder


def _nested(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


class SourceSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")
    folder: str = Field(min_length=1, max_length=255)
    """Below the tenant's directory, e.g. ``motijheel/aof``."""
    form_hint: str | None = Field(default=None, max_length=64, pattern=r"^[a-z][a-z0-9_.\-]*$")
    """A published Form Definition ID; identification still decides."""
    max_pending_pages: int = Field(default=2_000, ge=1, le=1_000_000)
    """Pickup pauses while the tenant has this many pages waiting."""
    after_success: Literal["move", "delete"] = "move"
    """Move received files to ``done/``, or delete them."""

    @field_validator("folder")
    @classmethod
    def _folder(cls, value: str) -> str:
        return check_folder(value)


class SourceChange(SourceSpec):
    source_id: str = Field(pattern=r"^src_[0-9a-f]{32}$")


class SourceRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    source_id: str = Field(pattern=r"^src_[0-9a-f]{32}$")


@dataclass(frozen=True, slots=True)
class SourceView:
    source_id: SourceId
    name: str
    kind: str
    folder: str
    form_hint: str | None
    max_pending_pages: int
    after_success: str
    status: str
    created_at: datetime
    updated_at: datetime


def _view(row: Any) -> SourceView:
    return SourceView(
        row.id,
        row.name,
        row.kind,
        row.folder,
        row.form_hint,
        row.max_pending_pages,
        row.after_success,
        row.status,
        row.created_at,
        row.updated_at,
    )


class SourceRegistry:
    """Reads sources. Implements ``ingestion.api.WatchSources`` for the worker."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def all(self, tenant: TenantId) -> list[SourceView]:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            rows = conn.execute(
                select(admin_ingestion_sources).order_by(
                    admin_ingestion_sources.c.status, admin_ingestion_sources.c.name
                )
            ).all()
        return [_view(r) for r in rows]

    def watched(self) -> list[WatchedFolder]:
        """Active watched folders of every active tenant."""
        with system_transaction(self.engine) as conn:
            tenants = list(
                conn.execute(
                    select(core_tenants.c.id).where(core_tenants.c.status == "active")
                ).scalars()
            )
        found: list[WatchedFolder] = []
        for tenant in tenants:
            with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
                rows = conn.execute(
                    select(admin_ingestion_sources)
                    .where(admin_ingestion_sources.c.status == "active")
                    .order_by(admin_ingestion_sources.c.id)
                ).all()
            found += [
                WatchedFolder(
                    tenant,
                    r.id,
                    r.folder,
                    r.form_hint,
                    r.max_pending_pages,
                    r.after_success == "delete",
                )
                for r in rows
            ]
        return found


# ---------------------------------------------------------------- change types


def _state(conn: Connection) -> str:
    rows = conn.execute(
        select(admin_ingestion_sources).order_by(admin_ingestion_sources.c.id)
    ).all()
    text = "\n".join(
        f"{r.id}\t{r.name}\t{r.folder}\t{r.form_hint}\t{r.max_pending_pages}\t{r.after_success}"
        f"\t{r.status}"
        for r in rows
    )
    return hashlib.sha256(text.encode()).hexdigest()


def _check_spec(conn: Connection, spec: SourceSpec, own: SourceId | None) -> None:
    others = conn.execute(
        select(admin_ingestion_sources.c.name, admin_ingestion_sources.c.folder).where(
            admin_ingestion_sources.c.status == "active",
            *([admin_ingestion_sources.c.id != own] if own is not None else []),
        )
    ).all()
    if any(o.name == spec.name for o in others):
        raise ChangeError(422, "source_name_taken")
    if any(_nested(o.folder.lower(), spec.folder.lower()) for o in others):
        raise ChangeError(422, "source_folder_overlaps")
    if spec.form_hint is not None:
        published = conn.execute(
            select(admin_form_definitions.c.form_id).where(
                admin_form_definitions.c.form_id == spec.form_hint,
                admin_form_definitions.c.status == "published",
            )
        ).first()
        if published is None:
            raise ChangeError(422, "form_hint_unknown")


def _active(conn: Connection, source_id: str) -> Any:
    row = conn.execute(
        select(admin_ingestion_sources).where(
            admin_ingestion_sources.c.id == SourceId.parse(source_id)
        )
    ).one_or_none()
    if row is None or row.status != "active":
        raise ChangeError(422, "source_not_active")
    return row


def _settings(spec: SourceSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "folder": spec.folder,
        "form_hint": spec.form_hint,
        "max_pending_pages": spec.max_pending_pages,
        "after_success": spec.after_success,
    }


class _SourceKind:
    propose_permission: Permission = Permission.CONFIG_PROPOSE
    approve_permission: Permission = Permission.CONFIG_APPROVE

    def fingerprint(self, conn: Connection, payload: BaseModel) -> str:
        return _state(conn)


class SourceCreateChange(_SourceKind):
    name: str = "source_create"
    payload_model: type[BaseModel] = SourceSpec

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        if not isinstance(payload, SourceSpec):
            raise ChangeError(422, "payload_invalid")
        _check_spec(conn, payload, None)
        return {"create": _settings(payload)}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        if not isinstance(payload, SourceSpec):
            raise ChangeError(422, "payload_invalid")
        conn.execute(
            admin_ingestion_sources.insert().values(
                id=SourceId.new(),
                tenant_id=require_tenant(),
                kind="watched_folder",
                status="active",
                changed_by=change_id,
                created_at=now,
                updated_at=now,
                **_settings(payload),
            )
        )


class SourceUpdateChange(_SourceKind):
    name: str = "source_update"
    payload_model: type[BaseModel] = SourceChange

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        if not isinstance(payload, SourceChange):
            raise ChangeError(422, "payload_invalid")
        row = _active(conn, payload.source_id)
        _check_spec(conn, payload, row.id)
        before = {k: getattr(row, k) for k in _settings(payload)}
        after = _settings(payload)
        changed = {k: {"from": before[k], "to": v} for k, v in after.items() if before[k] != v}
        if not changed:
            raise ChangeError(422, "nothing_to_change")
        return {"update": {"source_id": payload.source_id, "changes": changed}}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        if not isinstance(payload, SourceChange):
            raise ChangeError(422, "payload_invalid")
        row = _active(conn, payload.source_id)
        conn.execute(
            update(admin_ingestion_sources)
            .where(admin_ingestion_sources.c.id == row.id)
            .values(changed_by=change_id, updated_at=now, **_settings(payload))
        )


class SourceDisableChange(_SourceKind):
    """Stops pickup; files already in ``processing/`` stay there for the operators."""

    name: str = "source_disable"
    payload_model: type[BaseModel] = SourceRef

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        if not isinstance(payload, SourceRef):
            raise ChangeError(422, "payload_invalid")
        _active(conn, payload.source_id)
        return {"disable": {"source_id": payload.source_id}}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        if not isinstance(payload, SourceRef):
            raise ChangeError(422, "payload_invalid")
        row = _active(conn, payload.source_id)
        conn.execute(
            update(admin_ingestion_sources)
            .where(admin_ingestion_sources.c.id == row.id)
            .values(status="disabled", changed_by=change_id, updated_at=now)
        )
