"""Public interface of ocricr.admin.

Other feature modules may import from this file only (ADR 0002).
"""

from ocricr.admin.changes import (
    ChangeError,
    ChangeKind,
    ChangeRequests,
    ChangeStatus,
    ChangeView,
)
from ocricr.admin.role_changes import RoleMappingsChange, RoleMappingsPayload
from ocricr.admin.roles import BootstrapRefusedError, RoleMappings, bootstrap
from ocricr.admin.sessions import PendingSignIn, SessionPolicy, SessionStore, SessionView

__all__ = [
    "BootstrapRefusedError",
    "ChangeError",
    "ChangeKind",
    "ChangeRequests",
    "ChangeStatus",
    "ChangeView",
    "PendingSignIn",
    "RoleMappings",
    "RoleMappingsChange",
    "RoleMappingsPayload",
    "SessionPolicy",
    "SessionStore",
    "SessionView",
    "bootstrap",
    "change_kinds",
]


def change_kinds() -> list[ChangeKind]:
    """The change types of this release."""
    return [RoleMappingsChange()]
