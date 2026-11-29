"""Maker-checker change requests (Phase 1 plan §5.12; ADR 0029).

One mechanism for every configuration change that needs four eyes. A change request holds a typed
payload, the diff against the current state, the maker and their reason. Another user with the
checker permission approves it (after re-authenticating, checked by the API) or rejects it; the
maker may withdraw it. On approval the change is applied in the same transaction, and every step
is audited.

A request is **stale** when what it was based on changed meanwhile: each change type fingerprints
the state it changes, and approval refuses a request whose fingerprint no longer matches.

Change types implement ``ChangeKind`` (role mappings now; Form Definitions, sources, destinations,
API clients and review policy in later steps).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Final, Protocol

from pydantic import BaseModel
from sqlalchemy import Connection, Engine, select, update

from ocricr.admin.tables import admin_change_requests
from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType, Outcome
from ocricr.core.clock import Clock
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import ChangeRequestId, TenantId, UserId
from ocricr.core.log import get_logger
from ocricr.core.permissions import Permission
from ocricr.core.safe import SafeStr
from ocricr.core.tenancy import tenant_scope

log = get_logger(__name__)

MAX_REASON: Final = 500


class ChangeStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    STALE = "stale"


class ChangeError(Exception):
    """A refused step. ``code`` is a constant for the API and the audit log."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


class ChangeKind(Protocol):
    name: str
    """Stable identifier, e.g. ``role_mappings``."""
    payload_model: type[BaseModel]
    propose_permission: Permission
    approve_permission: Permission

    def fingerprint(self, conn: Connection, payload: BaseModel) -> str:
        """SHA-256 hex of the current state the change touches, in the tenant's transaction:
        a request goes stale when it differs at approval."""
        ...

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        """The diff the payload would make now; raises ``ChangeError(422, code)`` if invalid."""
        ...

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class ChangeView:
    change_id: ChangeRequestId
    kind: str
    status: ChangeStatus
    payload: Mapping[str, Any]
    diff: Mapping[str, Any]
    reason: str
    maker: UserId
    created_at: datetime
    decided_by: UserId | None
    decided_at: datetime | None
    decision_note: str | None


def _view(row: Any) -> ChangeView:
    return ChangeView(
        row.id,
        row.kind,
        ChangeStatus(row.status),
        row.payload,
        row.diff,
        row.reason,
        row.maker,
        row.created_at,
        row.decided_by,
        row.decided_at,
        row.decision_note,
    )


def _text(value: str, field: str) -> str:
    value = value.strip()
    if not value or len(value) > MAX_REASON:
        raise ChangeError(422, f"{field}_invalid")
    return value


class ChangeRequests:
    def __init__(
        self, engine: Engine, clock: Clock, audit: AuditLog, kinds: Sequence[ChangeKind]
    ) -> None:
        self.engine, self.clock, self.audit = engine, clock, audit
        self.kinds: dict[str, ChangeKind] = {k.name: k for k in kinds}

    def kind(self, name: str) -> ChangeKind:
        found = self.kinds.get(name)
        if found is None:
            raise ChangeError(404, "not_found")
        return found

    def _event(
        self,
        conn: Connection,
        kind: AuditType,
        actor: UserId,
        change_id: ChangeRequestId,
        outcome: Outcome = Outcome.SUCCESS,
        reason: str | None = None,
    ) -> None:
        self.audit.append(
            conn,
            AuditEvent(kind, ActorKind.USER, outcome, actor, {"change": change_id}, reason=reason),
        )

    def propose(
        self,
        tenant: TenantId,
        kind_name: str,
        payload: BaseModel,
        maker: UserId,
        reason: str,
        before: Callable[[Connection], None] | None = None,
    ) -> ChangeView:
        """``before`` runs first in the same transaction, e.g. to store the draft a request is
        about, so draft and request exist together or not at all."""
        kind = self.kind(kind_name)
        reason = _text(reason, "reason")
        change_id = ChangeRequestId.new()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            if before is not None:
                before(conn)
            diff = kind.validate(conn, payload)
            row = conn.execute(
                admin_change_requests.insert()
                .values(
                    id=change_id,
                    tenant_id=tenant,
                    kind=kind.name,
                    status=ChangeStatus.PENDING.value,
                    payload=payload.model_dump(mode="json"),
                    diff=diff,
                    base_fingerprint=kind.fingerprint(conn, payload),
                    reason=reason,
                    maker=maker,
                    created_at=self.clock.now(),
                )
                .returning(admin_change_requests)
            ).one()
            self._event(conn, AuditType.CHANGE_PROPOSED, maker, change_id)
        log.info("change.proposed", change_id=change_id, kind=SafeStr(kind.name))
        return _view(row)

    def get(self, tenant: TenantId, change_id: ChangeRequestId) -> ChangeView:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = conn.execute(
                select(admin_change_requests).where(admin_change_requests.c.id == change_id)
            ).one_or_none()
        if row is None:
            raise ChangeError(404, "not_found")
        return _view(row)

    def list(
        self,
        tenant: TenantId,
        *,
        status: ChangeStatus | None,
        after: tuple[datetime, ChangeRequestId] | None,
        limit: int,
        kind: str | None = None,
    ) -> list[ChangeView]:
        """Newest first; up to ``limit + 1`` rows so the caller can tell if there is more."""
        query = select(admin_change_requests).order_by(
            admin_change_requests.c.created_at.desc(), admin_change_requests.c.id.desc()
        )
        if kind is not None:
            query = query.where(admin_change_requests.c.kind == kind)
        if status is not None:
            query = query.where(admin_change_requests.c.status == status.value)
        if after is not None:
            created, last = after
            query = query.where(
                (admin_change_requests.c.created_at < created)
                | (
                    (admin_change_requests.c.created_at == created)
                    & (admin_change_requests.c.id < last)
                )
            )
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            rows = conn.execute(query.limit(limit + 1)).all()
        return [_view(r) for r in rows]

    def _lock_pending(self, conn: Connection, change_id: ChangeRequestId, kind_name: str) -> Any:
        row = conn.execute(
            select(admin_change_requests)
            .where(admin_change_requests.c.id == change_id)
            .with_for_update()
        ).one_or_none()
        if row is None or row.kind != kind_name:
            raise ChangeError(404, "not_found")
        if row.status != ChangeStatus.PENDING.value:
            raise ChangeError(409, "change_request_closed")
        return row

    def _close(
        self,
        conn: Connection,
        change_id: ChangeRequestId,
        status: ChangeStatus,
        by: UserId,
        note: str | None = None,
    ) -> Any:
        return conn.execute(
            update(admin_change_requests)
            .where(admin_change_requests.c.id == change_id)
            .values(
                status=status.value, decided_by=by, decided_at=self.clock.now(), decision_note=note
            )
            .returning(admin_change_requests)
        ).one()

    def approve(
        self, tenant: TenantId, kind_name: str, change_id: ChangeRequestId, checker: UserId
    ) -> ChangeView:
        """Apply the change. The API checks the checker's permission and recent sign-in."""
        kind = self.kind(kind_name)
        stale = False
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = self._lock_pending(conn, change_id, kind.name)
            if row.maker == checker:
                raise ChangeError(403, "maker_cannot_decide")
            payload = kind.payload_model.model_validate(row.payload)
            if kind.fingerprint(conn, payload) != row.base_fingerprint:
                closed = self._close(conn, change_id, ChangeStatus.STALE, checker)
                self._event(
                    conn, AuditType.CHANGE_STALE, checker, change_id, Outcome.DENIED, "stale"
                )
                stale = True
            else:
                kind.validate(conn, payload)
                kind.apply(conn, payload, change_id, self.clock.now())
                closed = self._close(conn, change_id, ChangeStatus.APPROVED, checker)
                self._event(conn, AuditType.CHANGE_APPROVED, checker, change_id)
        if stale:
            log.info("change.stale", change_id=change_id)
            raise ChangeError(409, "change_request_stale")
        log.info("change.approved", change_id=change_id, kind=SafeStr(kind.name))
        return _view(closed)

    def reject(
        self,
        tenant: TenantId,
        kind_name: str,
        change_id: ChangeRequestId,
        checker: UserId,
        note: str,
    ) -> ChangeView:
        kind = self.kind(kind_name)
        note = _text(note, "note")
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = self._lock_pending(conn, change_id, kind.name)
            if row.maker == checker:
                raise ChangeError(403, "maker_cannot_decide")
            closed = self._close(conn, change_id, ChangeStatus.REJECTED, checker, note)
            self._event(conn, AuditType.CHANGE_REJECTED, checker, change_id)
        return _view(closed)

    def withdraw(
        self, tenant: TenantId, kind_name: str, change_id: ChangeRequestId, maker: UserId
    ) -> ChangeView:
        kind = self.kind(kind_name)
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = self._lock_pending(conn, change_id, kind.name)
            if row.maker != maker:
                raise ChangeError(403, "only_maker_can_withdraw")
            closed = self._close(conn, change_id, ChangeStatus.WITHDRAWN, maker)
            self._event(conn, AuditType.CHANGE_WITHDRAWN, maker, change_id)
        return _view(closed)
