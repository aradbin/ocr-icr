"""Public interface of ocricr.pipeline.

Other feature modules may import from this file only (ADR 0002).
"""

from ocricr.pipeline.catalog import CatalogForm, DirectoryFormCatalog, FormCatalog
from ocricr.pipeline.documents import (
    DocumentEvent,
    DocumentLifecycle,
    DocumentNotFoundError,
    DocumentView,
    TransactionalQueue,
)
from ocricr.pipeline.pages import (
    PageNotFoundError,
    PageRecord,
    PageRegistry,
    PageStatus,
    PageView,
)
from ocricr.pipeline.quality import QaThresholds
from ocricr.pipeline.routing import DocumentFailureRouting
from ocricr.pipeline.stages import (
    AssembleHandler,
    IdentifyHandler,
    PreprocessHandler,
    QaHandler,
    RegisterHandler,
)

__all__ = [
    "AssembleHandler",
    "CatalogForm",
    "DirectoryFormCatalog",
    "DocumentEvent",
    "DocumentFailureRouting",
    "DocumentLifecycle",
    "DocumentNotFoundError",
    "DocumentView",
    "FormCatalog",
    "IdentifyHandler",
    "PageNotFoundError",
    "PageRecord",
    "PageRegistry",
    "PageStatus",
    "PageView",
    "PreprocessHandler",
    "QaHandler",
    "QaThresholds",
    "RegisterHandler",
    "TransactionalQueue",
]
