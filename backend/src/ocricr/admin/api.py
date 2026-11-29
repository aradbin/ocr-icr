"""Public interface of ocricr.admin.

Other feature modules may import from this file only (ADR 0002).
"""

from ocricr.admin.api_clients import (
    ApiClientCreate,
    ApiClientCreateChange,
    ApiClientRef,
    ApiClientRevokeChange,
    ApiClientRotateChange,
    ApiClients,
    ApiClientView,
)
from ocricr.admin.changes import (
    ChangeError,
    ChangeKind,
    ChangeRequests,
    ChangeStatus,
    ChangeView,
)
from ocricr.admin.destinations import (
    DestinationChange,
    DestinationCreateChange,
    DestinationDisableChange,
    DestinationRef,
    DestinationRegistry,
    DestinationSpec,
    DestinationUpdateChange,
    DestinationView,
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
    RegistryDefinitions,
    bundle_from_directory,
    check_bundle,
)
from ocricr.admin.role_changes import RoleMappingsChange, RoleMappingsPayload
from ocricr.admin.roles import BootstrapRefusedError, RoleMappings, bootstrap
from ocricr.admin.sessions import PendingSignIn, SessionPolicy, SessionStore, SessionView
from ocricr.admin.sources import (
    SourceChange,
    SourceCreateChange,
    SourceDisableChange,
    SourceRef,
    SourceRegistry,
    SourceSpec,
    SourceUpdateChange,
    SourceView,
)
from ocricr.core.crypto import ValueCipher

__all__ = [
    "MAX_BUNDLE_BYTES",
    "ApiClientCreate",
    "ApiClientRef",
    "ApiClientView",
    "ApiClients",
    "BootstrapRefusedError",
    "BundleError",
    "ChangeError",
    "ChangeKind",
    "ChangeRequests",
    "ChangeStatus",
    "ChangeView",
    "CheckedBundle",
    "DestinationChange",
    "DestinationCreateChange",
    "DestinationDisableChange",
    "DestinationRef",
    "DestinationRegistry",
    "DestinationSpec",
    "DestinationUpdateChange",
    "DestinationView",
    "FormBundle",
    "FormPublishChange",
    "FormPublishPayload",
    "FormRef",
    "FormRegistry",
    "FormRegistrySource",
    "FormRetireChange",
    "PendingSignIn",
    "RegisteredForm",
    "RegistryDefinitions",
    "RoleMappings",
    "RoleMappingsChange",
    "RoleMappingsPayload",
    "SessionPolicy",
    "SessionStore",
    "SessionView",
    "SourceChange",
    "SourceCreateChange",
    "SourceDisableChange",
    "SourceRef",
    "SourceRegistry",
    "SourceSpec",
    "SourceUpdateChange",
    "SourceView",
    "bootstrap",
    "bundle_from_directory",
    "change_kinds",
    "check_bundle",
]


def change_kinds(cipher: ValueCipher | None = None) -> list[ChangeKind]:
    """The change types of this release. API client types need the value cipher (tokens are
    sealed until picked up)."""
    kinds: list[ChangeKind] = [
        RoleMappingsChange(),
        FormPublishChange(),
        FormRetireChange(),
        SourceCreateChange(),
        SourceUpdateChange(),
        SourceDisableChange(),
        DestinationCreateChange(),
        DestinationUpdateChange(),
        DestinationDisableChange(),
    ]
    if cipher is not None:
        kinds += [
            ApiClientCreateChange(cipher),
            ApiClientRotateChange(cipher),
            ApiClientRevokeChange(cipher),
        ]
    return kinds
