"""Public interface of ocricr.pipeline.

Other feature modules may import from this file only (ADR 0002).
"""

from ocricr.pipeline.catalog import (
    CatalogError,
    CatalogForm,
    DirectoryFormCatalog,
    FormCatalog,
    load_catalog_form,
)
from ocricr.pipeline.documents import (
    DocumentEvent,
    DocumentLifecycle,
    DocumentNotFoundError,
    DocumentView,
    TransactionalQueue,
)
from ocricr.pipeline.fields import CropHandler, FieldCrops, FieldCropView, crop_key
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
    "CatalogError",
    "CatalogForm",
    "CropHandler",
    "DirectoryFormCatalog",
    "DocumentEvent",
    "DocumentFailureRouting",
    "DocumentLifecycle",
    "DocumentNotFoundError",
    "DocumentView",
    "FieldCropView",
    "FieldCrops",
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
    "crop_key",
    "load_catalog_form",
]
