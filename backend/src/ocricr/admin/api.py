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
from ocricr.admin.forms import (
    MAX_BUNDLE_BYTES,
    BundleError,
    CheckedBundle,
    FormBundle,
    FormPublishChange,
    FormPublishPayload,
    FormRef,
    FormRegistry,
    FormRegistrySource,
    FormRetireChange,
    RegisteredForm,
    bundle_from_directory,
    check_bundle,
)
from ocricr.admin.role_changes import RoleMappingsChange, RoleMappingsPayload
from ocricr.admin.roles import BootstrapRefusedError, RoleMappings, bootstrap
from ocricr.admin.sessions import PendingSignIn, SessionPolicy, SessionStore, SessionView

__all__ = [
    "MAX_BUNDLE_BYTES",
    "BootstrapRefusedError",
    "BundleError",
    "ChangeError",
    "ChangeKind",
    "ChangeRequests",
    "ChangeStatus",
    "ChangeView",
    "CheckedBundle",
    "FormBundle",
    "FormPublishChange",
    "FormPublishPayload",
    "FormRef",
    "FormRegistry",
    "FormRegistrySource",
    "FormRetireChange",
    "PendingSignIn",
    "RegisteredForm",
    "RoleMappings",
    "RoleMappingsChange",
    "RoleMappingsPayload",
    "SessionPolicy",
    "SessionStore",
    "SessionView",
    "bootstrap",
    "bundle_from_directory",
    "change_kinds",
    "check_bundle",
]


def change_kinds() -> list[ChangeKind]:
    """The change types of this release."""
    return [RoleMappingsChange(), FormPublishChange(), FormRetireChange()]
