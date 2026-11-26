"""Tables owned by ``ocricr.admin`` (ADR 0020 conventions; ADR 0026)."""

from __future__ import annotations

from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    Column,
    DateTime,
    Index,
    LargeBinary,
    String,
    Table,
    UniqueConstraint,
)

from ocricr.core.db import TypedId, metadata
from ocricr.core.ids import SessionId, TenantId, UserId

admin_users = Table(
    "admin_users",
    metadata,
    Column("id", TypedId(UserId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("idp_issuer", String(512), nullable=False),
    Column("idp_subject", String(255), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("last_login_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("tenant_id", "idp_issuer", "idp_subject"),
    comment="People who signed in, by their IdP identity. No names or passwords (ADR 0026).",
)

admin_sessions = Table(
    "admin_sessions",
    metadata,
    Column("id", TypedId(SessionId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("user_id", TypedId(UserId), nullable=False),
    Column("secret_hash", LargeBinary(32), nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("last_seen_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("auth_time", DateTime(timezone=True), nullable=False),
    Column("acr", String(128)),
    Column("groups", ARRAY(String(255)), nullable=False),
    Column("revoked_at", DateTime(timezone=True)),
    Column("revoke_reason", String(32)),
    CheckConstraint("(revoked_at IS NULL) = (revoke_reason IS NULL)", name="revoked"),
    CheckConstraint("expires_at > created_at", name="expiry"),
    Index("ix_admin_sessions_user", "user_id", "created_at"),
    comment=(
        "Server-side sessions. Only a SHA-256 of the cookie secret is stored; idle and absolute "
        "timeouts are enforced on every request (ADR 0026)."
    ),
)

admin_login_requests = Table(
    "admin_login_requests",
    metadata,
    Column("state_hash", LargeBinary(32), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("secrets", LargeBinary, nullable=False),
    Column("binding_hash", LargeBinary(32), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("reauth_session_id", TypedId(SessionId)),
    comment=(
        "Sign-ins waiting for the IdP's callback, used once and only by the browser that "
        "started them. Nonce and PKCE verifier are sealed with ValueCipher; state and "
        "browser binding are kept only as hashes."
    ),
)
