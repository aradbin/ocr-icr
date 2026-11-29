"""Users, server-side sessions and pending sign-ins (Phase 1 plan §5.10; ADR 0026).

- A session's cookie secret is 32 random bytes; only its SHA-256 is stored, so the table alone
  can't be used to take over a session.
- Idle (15 minutes) and absolute (10 hours) timeouts are checked on every request, from
  ``last_seen_at`` and ``expires_at``. A session found expired is revoked with the reason, so it
  can't come back.
- A pending sign-in is taken (deleted) when its callback arrives, so it works once, and only for
  the browser that started it: the callback must bring the same binding cookie (login CSRF). Its
  nonce and PKCE verifier are sealed with ``ValueCipher``; state and binding only as hashes.

Every method runs in the given tenant's scope: the tables are under forced row-level security.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy import ColumnElement, Engine, delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ocricr.admin.tables import admin_login_requests, admin_sessions, admin_users
from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType, Outcome
from ocricr.core.clock import Clock
from ocricr.core.crypto import ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import EntityId, SessionId, TenantId, UserId
from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr
from ocricr.core.tenancy import tenant_scope

log = get_logger(__name__)

LOGIN_TTL: Final = timedelta(minutes=10)
MAX_GROUPS: Final = 200


def _hash(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()


@dataclass(frozen=True, slots=True)
class SessionPolicy:
    idle: timedelta = timedelta(minutes=15)
    absolute: timedelta = timedelta(hours=10)
    touch_every: timedelta = timedelta(seconds=60)
    """``last_seen_at`` is written at most this often (fewer writes; the idle timeout is 15 min)."""


@dataclass(frozen=True, slots=True)
class SessionView:
    session_id: SessionId
    tenant: TenantId
    user_id: UserId
    created_at: datetime
    expires_at: datetime
    idle_expires_at: datetime
    auth_time: datetime
    acr: str | None
    groups: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PendingSignIn:
    nonce: str
    code_verifier: str
    created_at: datetime
    reauth_session: SessionId | None


@dataclass(frozen=True, slots=True)
class ActiveSession:
    """One of a person's live sessions, as they or an administrator see it (no secrets)."""

    session_id: SessionId
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime


class SessionStore:
    def __init__(
        self,
        engine: Engine,
        cipher: ValueCipher,
        clock: Clock,
        policy: SessionPolicy,
        audit: AuditLog,
    ) -> None:
        self.engine, self.cipher, self.clock, self.policy = engine, cipher, clock, policy
        self.audit = audit

    # ---------------------------------------------------------------- pending sign-ins

    def save_login(
        self,
        tenant: TenantId,
        state: str,
        binding: str,
        nonce: str,
        code_verifier: str,
        reauth_session: SessionId | None = None,
    ) -> None:
        now = self.clock.now()
        state_hash = _hash(state)
        plain = json.dumps({"nonce": nonce, "verifier": code_verifier}).encode()
        sealed = self.cipher.seal(tenant, f"admin_login_requests:{state_hash.hex()}", plain)
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            conn.execute(
                delete(admin_login_requests).where(
                    admin_login_requests.c.created_at < now - LOGIN_TTL
                )
            )
            conn.execute(
                admin_login_requests.insert().values(
                    state_hash=state_hash,
                    tenant_id=tenant,
                    secrets=sealed,
                    binding_hash=_hash(binding),
                    created_at=now,
                    reauth_session_id=reauth_session,
                )
            )

    def take_login(self, tenant: TenantId, state: str, binding: str) -> PendingSignIn | None:
        """The pending sign-in for ``state``, removed so it can't be used again. None unless it
        was started by the browser holding ``binding`` and is less than 10 minutes old."""
        state_hash = _hash(state)
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = conn.execute(
                delete(admin_login_requests)
                .where(admin_login_requests.c.state_hash == state_hash)
                .returning(
                    admin_login_requests.c.secrets,
                    admin_login_requests.c.binding_hash,
                    admin_login_requests.c.created_at,
                    admin_login_requests.c.reauth_session_id,
                )
            ).one_or_none()
        if row is None or row.created_at < self.clock.now() - LOGIN_TTL:
            return None
        if not hmac.compare_digest(row.binding_hash, _hash(binding)):
            log.warning("auth.login_binding_mismatch")
            return None
        plain = self.cipher.open(tenant, f"admin_login_requests:{state_hash.hex()}", row.secrets)
        data = json.loads(plain)
        return PendingSignIn(data["nonce"], data["verifier"], row.created_at, row.reauth_session_id)

    # ---------------------------------------------------------------- sessions

    def sign_in(
        self,
        tenant: TenantId,
        issuer: str,
        subject: str,
        *,
        auth_time: datetime,
        acr: str | None,
        groups: Sequence[object],
    ) -> tuple[SessionView, str]:
        """Create a session for the IdP identity, adding the user on first sign-in. Returns the
        session and its cookie secret (shown once, never stored)."""
        now = self.clock.now()
        secret = secrets.token_urlsafe(32)
        session_id = SessionId.new()
        kept_groups = tuple(g for g in groups if isinstance(g, str) and 0 < len(g) <= 255)
        # IdP claims are untrusted input: only short strings are kept.
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            user_id = conn.execute(
                pg_insert(admin_users)
                .values(
                    id=UserId.new(),
                    tenant_id=tenant,
                    idp_issuer=issuer,
                    idp_subject=subject,
                    created_at=now,
                    last_login_at=now,
                )
                .on_conflict_do_update(
                    index_elements=["tenant_id", "idp_issuer", "idp_subject"],
                    set_={"last_login_at": now},
                )
                .returning(admin_users.c.id)
            ).scalar_one()
            conn.execute(
                admin_sessions.insert().values(
                    id=session_id,
                    tenant_id=tenant,
                    user_id=user_id,
                    secret_hash=_hash(secret),
                    created_at=now,
                    last_seen_at=now,
                    expires_at=now + self.policy.absolute,
                    auth_time=min(auth_time, now),
                    acr=acr,
                    groups=list(kept_groups[:MAX_GROUPS]),
                )
            )
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.LOGIN,
                    ActorKind.USER,
                    actor=user_id,
                    targets={"session": session_id},
                ),
            )
        view = SessionView(
            session_id,
            tenant,
            user_id,
            now,
            now + self.policy.absolute,
            now + self.policy.idle,
            min(auth_time, now),
            acr,
            kept_groups[:MAX_GROUPS],
        )
        log.info("auth.session_created", session_id=session_id, user_id=user_id)
        return view, secret

    def resolve(self, tenant: TenantId, secret: str) -> SessionView | None:
        """The live session behind a cookie secret, or None. Expired sessions are revoked."""
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = conn.execute(
                select(admin_sessions).where(admin_sessions.c.secret_hash == _hash(secret))
            ).one_or_none()
            if row is None or row.revoked_at is not None:
                return None
            reason = None
            if now >= row.expires_at:
                reason = "absolute_timeout"
            elif now >= row.last_seen_at + self.policy.idle:
                reason = "idle_timeout"
            if reason is not None:
                conn.execute(
                    update(admin_sessions)
                    .where(admin_sessions.c.id == row.id, admin_sessions.c.revoked_at.is_(None))
                    .values(revoked_at=now, revoke_reason=reason)
                )
                self.audit.append(
                    conn,
                    AuditEvent(
                        AuditType.SESSION_EXPIRED,
                        ActorKind.SYSTEM,
                        actor="sessions",
                        targets={"session": row.id, "user": row.user_id},
                        reason=reason,
                    ),
                )
                log.info("auth.session_expired", session_id=row.id, reason=SafeStr(reason))
                return None
            last_seen = row.last_seen_at
            if now - last_seen >= self.policy.touch_every:
                conn.execute(
                    update(admin_sessions)
                    .where(admin_sessions.c.id == row.id)
                    .values(last_seen_at=now)
                )
                last_seen = now
        return SessionView(
            row.id,
            tenant,
            row.user_id,
            row.created_at,
            row.expires_at,
            min(row.expires_at, last_seen + self.policy.idle),
            row.auth_time,
            row.acr,
            tuple(row.groups),
        )

    def reauthenticated(
        self, tenant: TenantId, session_id: SessionId, *, auth_time: datetime, acr: str | None
    ) -> bool:
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            user_id = conn.execute(
                update(admin_sessions)
                .where(admin_sessions.c.id == session_id, admin_sessions.c.revoked_at.is_(None))
                .values(auth_time=min(auth_time, now), acr=acr, last_seen_at=now)
                .returning(admin_sessions.c.user_id)
            ).scalar_one_or_none()
            if user_id is not None:
                self.audit.append(
                    conn,
                    AuditEvent(
                        AuditType.REAUTHENTICATED,
                        ActorKind.USER,
                        actor=user_id,
                        targets={"session": session_id},
                    ),
                )
        changed = 0 if user_id is None else 1
        return changed == 1

    def session_identity(self, tenant: TenantId, session_id: SessionId) -> tuple[str, str] | None:
        """(issuer, subject) of a live session's user, to check a re-authentication is the same
        person."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = conn.execute(
                select(admin_users.c.idp_issuer, admin_users.c.idp_subject)
                .select_from(
                    admin_sessions.join(admin_users, admin_users.c.id == admin_sessions.c.user_id)
                )
                .where(admin_sessions.c.id == session_id, admin_sessions.c.revoked_at.is_(None))
            ).one_or_none()
        return None if row is None else (row.idp_issuer, row.idp_subject)

    def login_failed(self, tenant: TenantId, reason: SafeStr) -> None:
        """Audit a refused sign-in with its reason code (e.g. ``mfa_missing``)."""
        self.audit.record(
            self.engine,
            tenant,
            AuditEvent(
                AuditType.LOGIN_FAILED,
                ActorKind.ANONYMOUS,
                outcome=Outcome.FAILURE,
                reason=str(reason),
            ),
        )

    def revoke(self, tenant: TenantId, session_id: SessionId, reason: SafeStr) -> None:
        """End a session: ``signed_out`` by its user, or ``replaced`` by a new sign-in."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            user_id = conn.execute(
                update(admin_sessions)
                .where(admin_sessions.c.id == session_id, admin_sessions.c.revoked_at.is_(None))
                .values(revoked_at=self.clock.now(), revoke_reason=reason)
                .returning(admin_sessions.c.user_id)
            ).scalar_one_or_none()
            if user_id is not None:
                self.audit.append(
                    conn,
                    AuditEvent(
                        AuditType.LOGOUT,
                        ActorKind.USER,
                        actor=user_id,
                        targets={"session": session_id},
                        reason=str(reason),
                    ),
                )
        log.info("auth.session_revoked", session_id=session_id, reason=reason)

    # ---------------------------------------------------------------- ending sessions early

    def active(self, tenant: TenantId, user_id: UserId) -> list[ActiveSession]:
        """The person's live sessions, newest first (ASVS V7.5.2)."""
        now = self.clock.now()
        s = admin_sessions
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            rows = conn.execute(
                select(s.c.id, s.c.created_at, s.c.last_seen_at, s.c.expires_at)
                .where(
                    s.c.user_id == user_id,
                    s.c.revoked_at.is_(None),
                    s.c.expires_at > now,
                    s.c.last_seen_at > now - self.policy.idle,
                )
                .order_by(s.c.created_at.desc())
            ).all()
        return [ActiveSession(r.id, r.created_at, r.last_seen_at, r.expires_at) for r in rows]

    def knows(self, tenant: TenantId, user_id: UserId) -> bool:
        """Whether the person has ever signed in to this tenant."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            found = conn.execute(
                select(admin_users.c.id).where(admin_users.c.id == user_id)
            ).one_or_none()
        return found is not None

    def revoke_sessions(
        self,
        tenant: TenantId,
        reason: SafeStr,
        *,
        actor_kind: ActorKind,
        actor: EntityId | str,
        user_id: UserId | None = None,
        session_id: SessionId | None = None,
        keep: SessionId | None = None,
    ) -> int:
        """End live sessions at once; see ``end_sessions``."""
        return end_sessions(
            self.engine,
            self.clock,
            self.audit,
            tenant,
            reason,
            actor_kind=actor_kind,
            actor=actor,
            user_id=user_id,
            session_id=session_id,
            keep=keep,
        )


def end_sessions(
    engine: Engine,
    clock: Clock,
    audit: AuditLog,
    tenant: TenantId,
    reason: SafeStr,
    *,
    actor_kind: ActorKind,
    actor: EntityId | str,
    user_id: UserId | None = None,
    session_id: SessionId | None = None,
    keep: SessionId | None = None,
) -> int:
    """End live sessions at once: one session, all of a person's (but ``keep``), or, with
    neither ``user_id`` nor ``session_id``, every session of the tenant. Audited as one
    ``auth.sessions_revoked`` event in the same transaction; returns how many ended."""
    s = admin_sessions
    conditions: list[ColumnElement[bool]] = [s.c.revoked_at.is_(None)]
    if user_id is not None:
        conditions.append(s.c.user_id == user_id)
    if session_id is not None:
        conditions.append(s.c.id == session_id)
    if keep is not None:
        conditions.append(s.c.id != keep)
    targets: dict[str, SessionId | UserId] = {}
    if user_id is not None:
        targets["user"] = user_id
    if session_id is not None:
        targets["session"] = session_id
    with tenant_scope(tenant), tenant_transaction(engine) as conn:
        ended = conn.execute(
            update(s)
            .where(*conditions)
            .values(revoked_at=clock.now(), revoke_reason=reason)
            .returning(s.c.id)
        ).all()
        if ended:
            audit.append(
                conn,
                AuditEvent(
                    AuditType.SESSIONS_REVOKED,
                    actor_kind,
                    actor=actor,
                    targets=targets,
                    reason=str(reason),
                ),
            )
    log.info("auth.sessions_revoked", count=len(ended), reason=reason)
    return len(ended)
