"""Public interface of ocricr.pipeline.

Other feature modules may import from this file only (ADR 0002).
"""

from ocricr.pipeline.attached_cards import CardSource, CardState, same_value
from ocricr.pipeline.card_values import (
    CardDefinitionError,
    CardStage,
    CardValues,
    CardValueView,
    load_card_definitions,
)
from ocricr.pipeline.catalog import (
    CatalogError,
    CatalogForm,
    DirectoryFormCatalog,
    FormCatalog,
    FormSource,
    RegistryFormCatalog,
    catalog_form,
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
from ocricr.pipeline.manual import (
    Classification,
    ManualError,
    PageKind,
    align_page,
    classify_page,
    corner_homography,
    retry_document,
)
from ocricr.pipeline.pages import (
    PageNotFoundError,
    PageRecord,
    PageRegistry,
    PageStatus,
    PageView,
)
from ocricr.pipeline.preview import render_preview
from ocricr.pipeline.quality import QaThresholds
from ocricr.pipeline.queues import (
    RefusedPage,
    StateCount,
    StoppedDocument,
    WaitingPage,
    document_counts,
    refused_page_count,
    refused_pages,
    stopped_documents,
    waiting_page_count,
    waiting_pages,
)
from ocricr.pipeline.records import (
    CropLocation,
    DocumentRecord,
    document_record,
    verified_between,
)
from ocricr.pipeline.routing import DocumentFailureRouting
from ocricr.pipeline.stages import (
    EXPORT_ATTEMPTS,
    EXPORT_JOB,
    REVIEW_JOB,
    AssembleHandler,
    IdentifyHandler,
    PreprocessHandler,
    QaHandler,
    RegisterHandler,
    export_job,
    review_job,
)

__all__ = [
    "EXPORT_ATTEMPTS",
    "EXPORT_JOB",
    "REVIEW_JOB",
    "AssembleHandler",
    "CardDefinitionError",
    "CardSource",
    "CardStage",
    "CardState",
    "CardValueView",
    "CardValues",
    "CatalogError",
    "CatalogForm",
    "Classification",
    "CropHandler",
    "CropLocation",
    "DirectoryFormCatalog",
    "DocumentEvent",
    "DocumentFailureRouting",
    "DocumentLifecycle",
    "DocumentNotFoundError",
    "DocumentRecord",
    "DocumentView",
    "FieldCropView",
    "FieldCrops",
    "FormCatalog",
    "FormSource",
    "IdentifyHandler",
    "ManualError",
    "PageKind",
    "PageNotFoundError",
    "PageRecord",
    "PageRegistry",
    "PageStatus",
    "PageView",
    "PreprocessHandler",
    "QaHandler",
    "QaThresholds",
    "RefusedPage",
    "RegisterHandler",
    "RegistryFormCatalog",
    "StateCount",
    "StoppedDocument",
    "TransactionalQueue",
    "WaitingPage",
    "align_page",
    "catalog_form",
    "classify_page",
    "corner_homography",
    "crop_key",
    "document_counts",
    "document_record",
    "export_job",
    "load_card_definitions",
    "load_catalog_form",
    "refused_page_count",
    "refused_pages",
    "render_preview",
    "retry_document",
    "review_job",
    "same_value",
    "stopped_documents",
    "verified_between",
    "waiting_page_count",
    "waiting_pages",
]
