"""Tables owned by ``ocricr.admin`` (ADR 0020 conventions; ADR 0026)."""

from __future__ import annotations

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from ocricr.core.db import TypedId, metadata
from ocricr.core.ids import (
    ApiClientId,
    ChangeRequestId,
    DestinationId,
    SessionId,
    SourceId,
    TenantId,
    UserId,
)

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

_ROLES = "'operator', 'senior_verifier', 'supervisor', 'config_admin', 'system_admin', 'auditor'"

admin_role_mappings = Table(
    "admin_role_mappings",
    metadata,
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("idp_group", String(255), nullable=False),
    Column("role", String(32), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("created_by", String(64), nullable=False),
    PrimaryKeyConstraint("tenant_id", "idp_group", "role"),
    CheckConstraint(f"role IN ({_ROLES})", name="role"),
    CheckConstraint("length(idp_group) > 0", name="group"),
    comment=(
        "Which IdP groups hold which role, per tenant. The application may only read it: "
        "changes go through maker-checker (step 12) or the first-install bootstrap."
    ),
)

_CHANGE_STATES = "'pending', 'approved', 'rejected', 'withdrawn', 'stale'"

admin_change_requests = Table(
    "admin_change_requests",
    metadata,
    Column("id", TypedId(ChangeRequestId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("kind", String(32), nullable=False),
    Column("status", String(16), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("diff", JSONB, nullable=False),
    Column("base_fingerprint", String(64), nullable=False),
    Column("reason", String(500), nullable=False),
    Column("maker", TypedId(UserId), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("decided_by", TypedId(UserId)),
    Column("decided_at", DateTime(timezone=True)),
    Column("decision_note", String(500)),
    CheckConstraint(f"status IN ({_CHANGE_STATES})", name="status"),
    CheckConstraint(
        "(status = 'pending') = (decided_at IS NULL) "
        "AND (status = 'pending') = (decided_by IS NULL)",
        name="decided",
    ),
    CheckConstraint("status <> 'approved' OR decided_by <> maker", name="four_eyes"),
    Index("ix_admin_change_requests_status", "tenant_id", "status", "created_at"),
    comment=(
        "Maker-checker change requests (ADR 0029): proposed configuration change, its diff and "
        "the fingerprint of what it was based on. Approval applies it in the same transaction."
    ),
)

admin_form_definitions = Table(
    "admin_form_definitions",
    metadata,
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("form_id", String(64), nullable=False),
    Column("version", String(32), nullable=False),
    Column("status", String(16), nullable=False),
    Column("definition_yaml", Text, nullable=False),
    Column("definition_sha256", String(64), nullable=False),
    Column("templates", JSONB, nullable=False),
    Column("submitted_by", TypedId(UserId), nullable=False),
    Column("submitted_at", DateTime(timezone=True), nullable=False),
    Column("published_at", DateTime(timezone=True)),
    Column("retired_at", DateTime(timezone=True)),
    PrimaryKeyConstraint("tenant_id", "form_id", "version"),
    CheckConstraint("status IN ('draft', 'published', 'retired')", name="status"),
    CheckConstraint(
        "(status = 'draft') = (published_at IS NULL) "
        "AND (status = 'retired') = (retired_at IS NOT NULL)",
        name="dates",
    ),
    comment=(
        "Form Definitions per tenant (plan 5.8): YAML, its SHA-256 and the template objects. "
        "Content is immutable; status moves draft -> published -> retired through change "
        "requests (ADR 0029)."
    ),
)

admin_api_clients = Table(
    "admin_api_clients",
    metadata,
    Column("id", TypedId(ApiClientId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("name", String(100), nullable=False),
    Column("status", String(16), nullable=False),
    Column("secret_hash", LargeBinary(32), nullable=False, unique=True),
    Column("issued_by_change", TypedId(ChangeRequestId), nullable=False),
    Column("sealed_token", LargeBinary),
    Column("token_retrievable_until", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("rotated_at", DateTime(timezone=True)),
    Column("revoked_at", DateTime(timezone=True)),
    Column("last_used_at", DateTime(timezone=True)),
    CheckConstraint("status IN ('active', 'revoked')", name="status"),
    CheckConstraint("(status = 'revoked') = (revoked_at IS NOT NULL)", name="revoked"),
    CheckConstraint("(sealed_token IS NULL) = (token_retrievable_until IS NULL)", name="pickup"),
    comment=(
        "Machine clients for ingestion (ADR 0038): a SHA-256 of the token secret only; the "
        "token is sealed until its one pickup by the maker of the approved request."
    ),
)

admin_ingestion_sources = Table(
    "admin_ingestion_sources",
    metadata,
    Column("id", TypedId(SourceId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("name", String(100), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("folder", String(255), nullable=False),
    Column("form_hint", String(64)),
    Column("max_pending_pages", Integer, nullable=False),
    Column("after_success", String(8), nullable=False),
    Column("status", String(16), nullable=False),
    Column("changed_by", TypedId(ChangeRequestId), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("kind IN ('watched_folder')", name="kind"),
    CheckConstraint("status IN ('active', 'disabled')", name="status"),
    CheckConstraint("after_success IN ('move', 'delete')", name="after_success"),
    CheckConstraint("max_pending_pages > 0", name="max_pending_pages"),
    Index(
        "ix_admin_ingestion_sources_active_folder",
        "tenant_id",
        "folder",
        unique=True,
        postgresql_where=text("status = 'active'"),
    ),
    comment=(
        "Ingestion sources (ADR 0039): watched folders below <watch_root>/<tenant id>/, "
        "changed only through change requests."
    ),
)

admin_export_destinations = Table(
    "admin_export_destinations",
    metadata,
    Column("id", TypedId(DestinationId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("name", String(100), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("format", String(8), nullable=False),
    Column("form_id", String(64)),
    Column("required", Boolean, nullable=False),
    Column("folder", String(255)),
    Column("csv_columns", ARRAY(String(64)), nullable=False, server_default="{}"),
    Column("csv_dialect", String(8), nullable=False),
    Column("status", String(16), nullable=False),
    Column("changed_by", TypedId(ChangeRequestId), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("url", String(2000)),
    Column("mutual_tls", Boolean, nullable=False, server_default="false"),
    Column("signing_secret", LargeBinary),
    Column("secret_issued_by", TypedId(ChangeRequestId)),
    Column("secret_retrievable_until", DateTime(timezone=True)),
    Column("api_client_id", TypedId(ApiClientId)),
    CheckConstraint("kind IN ('file_drop', 'webhook', 'pull')", name="kind"),
    CheckConstraint("format IN ('json', 'csv')", name="format"),
    CheckConstraint("csv_dialect IN ('plain', 'excel')", name="csv_dialect"),
    CheckConstraint("status IN ('active', 'disabled')", name="status"),
    CheckConstraint("kind <> 'file_drop' OR folder IS NOT NULL", name="folder"),
    CheckConstraint(
        "(kind = 'webhook') = (url IS NOT NULL)"
        " AND (kind <> 'webhook' OR (signing_secret IS NOT NULL AND secret_issued_by IS NOT NULL))",
        name="webhook",
    ),
    CheckConstraint("(kind = 'pull') = (api_client_id IS NOT NULL)", name="pull"),
    Index(
        "ix_admin_export_destinations_active_name",
        "tenant_id",
        "name",
        unique=True,
        postgresql_where=text("status = 'active'"),
    ),
    Index(
        "ix_admin_export_destinations_pull_client",
        "api_client_id",
        postgresql_where=text("kind = 'pull' AND status = 'active'"),
    ),
    comment=(
        "Export destinations (ADR 0032): where verified documents go and in which format, "
        "changed only through change requests. No destination, no export."
    ),
)
