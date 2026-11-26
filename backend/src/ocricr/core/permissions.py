"""Permissions that API routes declare (Phase 1 plan §5.9, §5.11; ADR 0037).

Every route names exactly one permission, or is explicitly public. Roles are sets of permissions,
mapped from IdP groups (step 11, ADR 0027), which may still rename or split these. Object-level
checks (a task's holder, the tenant) come on top, in the feature modules.
"""

from __future__ import annotations

from enum import StrEnum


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
    CONFIG_READ = "config.read"
    CONFIG_PROPOSE = "config.propose"
    """Propose Form Definitions, sources, destinations and review policy."""
    CONFIG_APPROVE = "config.approve"
    """Approve someone else's proposal (maker-checker)."""
    SYSTEM_ADMIN = "system.admin"
    """Role mappings, API clients, system settings. No document content."""
    AUDIT_READ = "audit.read"
    """Read the audit log and verify the chain. No document content."""
