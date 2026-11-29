"""Permissions that API routes declare (Phase 1 plan §5.9, §5.11; ADR 0037).

Every route names exactly one permission, or is explicitly public (ADR 0037). Roles are sets of
permissions; users get roles from their IdP groups (ADR 0027). Object-level checks (a task's
holder, the tenant) come on top, in the feature modules.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Final


class Permission(StrEnum):
    BATCH_UPLOAD = "batch.upload"
    """Upload batches (if enabled for the tenant)."""
    TASK_WORK = "task.work"
    """Claim and key review tasks; see the crops of tasks one holds."""
    TASK_ADJUDICATE = "task.adjudicate"
    """Resolve double-keying mismatches; document mode for assigned documents."""
    QUEUE_MANAGE = "queue.manage"
    """Queue overview, reassignment and priority."""
    EXCEPTION_HANDLE = "exception.handle"
    """Exception, classification and manual-alignment queues."""
    DOCUMENT_VIEW = "document.view"
    EXPORT_REQUEST = "export.request"
    EXPORT_PULL = "export.pull"
    """Fetch verified results through the pull API. Machine clients only: an API client holds it
    while a pull destination approved through maker-checker names it (ADR 0032). No role."""
    CONFIG_READ = "config.read"
    CONFIG_PROPOSE = "config.propose"
    """Propose Form Definitions, sources, destinations and review policy."""
    CONFIG_APPROVE = "config.approve"
    """Approve someone else's proposal (maker-checker)."""
    SESSION_REVOKE = "session.revoke"
    """End another person's sessions at once (a person who left, or lost a device; ADR 0027)."""
    SYSTEM_ADMIN = "system.admin"
    """Role mappings, API clients, system settings. No document content."""
    AUDIT_READ = "audit.read"
    """Read the audit log and verify the chain. No document content."""


class Role(StrEnum):
    """Phase 1 roles (plan §5.11; ADR 0027). Users get roles from their IdP groups."""

    OPERATOR = "operator"
    SENIOR_VERIFIER = "senior_verifier"
    SUPERVISOR = "supervisor"
    CONFIG_ADMIN = "config_admin"
    SYSTEM_ADMIN = "system_admin"
    AUDITOR = "auditor"


_P = Permission

ROLE_PERMISSIONS: Final[Mapping[Role, frozenset[Permission]]] = {
    Role.OPERATOR: frozenset({_P.BATCH_UPLOAD, _P.TASK_WORK}),
    Role.SENIOR_VERIFIER: frozenset({_P.BATCH_UPLOAD, _P.TASK_WORK, _P.TASK_ADJUDICATE}),
    Role.SUPERVISOR: frozenset(
        {
            _P.QUEUE_MANAGE,
            _P.EXCEPTION_HANDLE,
            _P.DOCUMENT_VIEW,
            _P.EXPORT_REQUEST,
            _P.SESSION_REVOKE,
        }
    ),
    Role.CONFIG_ADMIN: frozenset({_P.CONFIG_READ, _P.CONFIG_PROPOSE, _P.CONFIG_APPROVE}),
    Role.SYSTEM_ADMIN: frozenset({_P.SYSTEM_ADMIN, _P.CONFIG_READ, _P.SESSION_REVOKE}),
    Role.AUDITOR: frozenset({_P.AUDIT_READ, _P.CONFIG_READ}),
}
"""Code, not configuration: what a role may do is part of the release and reviewed with it.
Which IdP groups hold which role is configuration (``admin_role_mappings``)."""

MACHINE_PERMISSIONS: Final = frozenset({_P.EXPORT_PULL})
"""Held only by API clients, never by a role: people see documents in document mode."""

CONTENT_PERMISSIONS: Final = frozenset(
    {
        _P.BATCH_UPLOAD,
        _P.TASK_WORK,
        _P.TASK_ADJUDICATE,
        _P.QUEUE_MANAGE,
        _P.EXCEPTION_HANDLE,
        _P.DOCUMENT_VIEW,
        _P.EXPORT_REQUEST,
        _P.EXPORT_PULL,
    }
)
"""Permissions that reach document content (images, crops, values). System admins and auditors
never hold any of them (plan §5.11)."""

NO_CONTENT_ROLES: Final = frozenset({Role.SYSTEM_ADMIN, Role.AUDITOR})


def permissions_for(roles: frozenset[Role]) -> frozenset[Permission]:
    granted: frozenset[Permission] = frozenset()
    for role in roles:
        granted |= ROLE_PERMISSIONS[role]
    return granted
