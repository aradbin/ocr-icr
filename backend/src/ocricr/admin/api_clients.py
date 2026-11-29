"""API clients: machine credentials for ingestion (Phase 1 plan §5.10, §5.4; ADR 0038).

A client belongs to one tenant and may upload (``batch.upload``); it may also fetch results
(``export.pull``) while an active pull destination names it (ADR 0032). Its token is
``ocr1.<tenant>.<client>.<secret>`` with 32 random bytes of secret; only a SHA-256 of the secret is
stored. The tenant part is not secret: it lets the lookup run under the tenant's row-level security.

Clients are created, rotated and revoked only through change requests (two system admins). On
approval the new token is sealed with ``ValueCipher``; the **maker** of that request picks it up
**once**, within 24 hours, after which only its hash remains. The checker never sees it.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, Engine, select, update

from ocricr.admin.changes import ChangeError
from ocricr.admin.tables import (
    admin_api_clients,
    admin_change_requests,
    admin_export_destinations,
)
from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.clock import Clock
from ocricr.core.crypto import ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import ApiClientId, ChangeRequestId, TenantId, UserId
from ocricr.core.permissions import Permission
from ocricr.core.tenancy import require_tenant, tenant_scope

PICKUP_WINDOW: Final = timedelta(hours=24)
TOUCH_EVERY: Final = timedelta(minutes=1)
_TOKEN_RE: Final = re.compile(
    r"^ocr1\.(ten_[0-9a-f]{32})\.(cli_[0-9a-f]{32})\.([A-Za-z0-9_-]{43})$"
)


def _hash(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()


def _context(client_id: ApiClientId) -> str:
    return f"admin_api_clients:{client_id}:token"


def parse_token(text: str) -> tuple[TenantId, ApiClientId, str] | None:
    match = _TOKEN_RE.fullmatch(text)
    if match is None:
        return None
    return TenantId.parse(match[1]), ApiClientId.parse(match[2]), match[3]


@dataclass(frozen=True, slots=True)
class ApiClientView:
    client_id: ApiClientId
    name: str
    status: str
    created_at: datetime
    rotated_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    pickup_pending: bool


class ApiClients:
    def __init__(self, engine: Engine, cipher: ValueCipher, clock: Clock, audit: AuditLog) -> None:
        self.engine, self.cipher, self.clock, self.audit = engine, cipher, clock, audit

    def authenticate(self, token: str) -> tuple[TenantId, ApiClientId, bool] | None:
        """(tenant, client, may pull results), or None."""
        parsed = parse_token(token)
        if parsed is None:
            return None
        tenant, client_id, secret = parsed
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = conn.execute(
                select(
                    admin_api_clients.c.secret_hash,
                    admin_api_clients.c.status,
                    admin_api_clients.c.last_used_at,
                ).where(admin_api_clients.c.id == client_id)
            ).one_or_none()
            if row is None or row.status != "active":
                return None
            if not hmac.compare_digest(row.secret_hash, _hash(secret)):
                return None
            if row.last_used_at is None or now - row.last_used_at >= TOUCH_EVERY:
                conn.execute(
                    update(admin_api_clients)
                    .where(admin_api_clients.c.id == client_id)
                    .values(last_used_at=now)
                )
            pulls = conn.execute(
                select(admin_export_destinations.c.id)
                .where(
                    admin_export_destinations.c.kind == "pull",
                    admin_export_destinations.c.api_client_id == client_id,
                    admin_export_destinations.c.status == "active",
                )
                .limit(1)
            ).first()
        return tenant, client_id, pulls is not None

    def all(self, tenant: TenantId) -> list[ApiClientView]:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            rows = conn.execute(select(admin_api_clients).order_by(admin_api_clients.c.name)).all()
        return [
            ApiClientView(
                r.id,
                r.name,
                r.status,
                r.created_at,
                r.rotated_at,
                r.revoked_at,
                r.last_used_at,
                r.sealed_token is not None,
            )
            for r in rows
        ]

    def pick_up(self, tenant: TenantId, client_id: ApiClientId, user: UserId) -> str:
        """The token of a newly issued or rotated client: for the maker of the approved request,
        once, within 24 hours."""
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = conn.execute(
                select(admin_api_clients, admin_change_requests.c.maker)
                .join(
                    admin_change_requests,
                    admin_change_requests.c.id == admin_api_clients.c.issued_by_change,
                )
                .where(admin_api_clients.c.id == client_id)
                .with_for_update(of=admin_api_clients)
            ).one_or_none()
            if row is None:
                raise ChangeError(404, "not_found")
            if row.maker != user:
                raise ChangeError(403, "only_maker_can_pick_up")
            if row.sealed_token is None:
                raise ChangeError(410, "token_already_picked_up")
            if now > row.token_retrievable_until or row.status != "active":
                raise ChangeError(410, "token_pickup_expired")
            token = self.cipher.open(tenant, _context(client_id), row.sealed_token).decode()
            conn.execute(
                update(admin_api_clients)
                .where(admin_api_clients.c.id == client_id)
                .values(sealed_token=None, token_retrievable_until=None)
            )
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.API_CLIENT_PICKED_UP,
                    ActorKind.USER,
                    actor=user,
                    targets={"api_client": client_id},
                ),
            )
        return token


# ---------------------------------------------------------------- change types


class ApiClientCreate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")
    """What the client is, e.g. ``Branch scanner gateway``."""


class ApiClientRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    client_id: str = Field(pattern=r"^cli_[0-9a-f]{32}$")


def _issue(cipher: ValueCipher, client_id: ApiClientId, now: datetime) -> dict[str, Any]:
    secret = secrets.token_urlsafe(32)
    token = f"ocr1.{require_tenant()}.{client_id}.{secret}"
    return {
        "secret_hash": _hash(secret),
        "sealed_token": cipher.seal(require_tenant(), _context(client_id), token.encode()),
        "token_retrievable_until": now + PICKUP_WINDOW,
    }


def _clients_state(conn: Connection) -> str:
    rows = conn.execute(
        select(
            admin_api_clients.c.id, admin_api_clients.c.name, admin_api_clients.c.status
        ).order_by(admin_api_clients.c.id)
    ).all()
    return hashlib.sha256(
        "\n".join(f"{r.id}\t{r.name}\t{r.status}" for r in rows).encode()
    ).hexdigest()


def _client(conn: Connection, payload: BaseModel) -> ApiClientId:
    if not isinstance(payload, ApiClientRef):
        raise ChangeError(422, "payload_invalid")
    client_id = ApiClientId.parse(payload.client_id)
    status = conn.execute(
        select(admin_api_clients.c.status).where(admin_api_clients.c.id == client_id)
    ).scalar_one_or_none()
    if status != "active":
        raise ChangeError(422, "client_not_active")
    return client_id


class _ClientKind:
    propose_permission: Permission = Permission.SYSTEM_ADMIN
    approve_permission: Permission = Permission.SYSTEM_ADMIN

    def __init__(self, cipher: ValueCipher) -> None:
        self.cipher = cipher

    def fingerprint(self, conn: Connection, payload: BaseModel) -> str:
        return _clients_state(conn)


class ApiClientCreateChange(_ClientKind):
    name: str = "api_client_create"
    payload_model: type[BaseModel] = ApiClientCreate

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        if not isinstance(payload, ApiClientCreate):
            raise ChangeError(422, "payload_invalid")
        taken = conn.execute(
            select(admin_api_clients.c.id).where(
                admin_api_clients.c.name == payload.name, admin_api_clients.c.status == "active"
            )
        ).first()
        if taken is not None:
            raise ChangeError(422, "client_name_taken")
        return {"create": {"name": payload.name}}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        if not isinstance(payload, ApiClientCreate):
            raise ChangeError(422, "payload_invalid")
        client_id = ApiClientId.new()
        conn.execute(
            admin_api_clients.insert().values(
                id=client_id,
                tenant_id=require_tenant(),
                name=payload.name,
                status="active",
                issued_by_change=change_id,
                created_at=now,
                **_issue(self.cipher, client_id, now),
            )
        )


class ApiClientRotateChange(_ClientKind):
    """A new secret; the old one stops working at once."""

    name: str = "api_client_rotate"
    payload_model: type[BaseModel] = ApiClientRef

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        return {"rotate": {"client_id": str(_client(conn, payload))}}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        client_id = _client(conn, payload)
        conn.execute(
            update(admin_api_clients)
            .where(admin_api_clients.c.id == client_id)
            .values(
                issued_by_change=change_id, rotated_at=now, **_issue(self.cipher, client_id, now)
            )
        )


class ApiClientRevokeChange(_ClientKind):
    name: str = "api_client_revoke"
    payload_model: type[BaseModel] = ApiClientRef

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        return {"revoke": {"client_id": str(_client(conn, payload))}}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        client_id = _client(conn, payload)
        conn.execute(
            update(admin_api_clients)
            .where(admin_api_clients.c.id == client_id)
            .values(
                status="revoked", revoked_at=now, sealed_token=None, token_retrievable_until=None
            )
        )
