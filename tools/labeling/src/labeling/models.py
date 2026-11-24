"""File formats of a labeling bundle."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field

from ocricr.core.schemas.common import (
    FieldName,
    OpaqueId,
    RelativePath,
    SemVer,
    Slug,
    StrictModel,
)
from ocricr.core.schemas.dataset import FileRef, Split
from ocricr.core.schemas.result import FieldValue

GUIDE_VERSION = "1.0.0"
"""Version of docs/data/labeling-guide.md that this tooling implements."""


class Marker(StrEnum):
    """Labeling-guide markers (docs/data/labeling-guide.md §4)."""

    ILLEGIBLE = "illegible"
    STRUCK_THROUGH = "struck_through"
    OUTSIDE_BOX = "outside_box"
    WRONG_SCRIPT = "wrong_script"
    BAD_CROP = "bad_crop"
    UNCERTAIN = "uncertain"


class ScanItem(StrictModel):
    """One document to label: its pages and which form it is (no ground truth yet)."""

    item_id: OpaqueId
    split: Split
    group_key: OpaqueId
    form_id: Slug
    form_version: SemVer
    pages: Annotated[tuple[FileRef, ...], Field(min_length=1)]


class Option(StrictModel):
    value: Slug
    label: str


class Task(StrictModel):
    task_id: OpaqueId
    item_id: OpaqueId
    field: FieldName
    field_type: Slug
    label: str
    """The field's printed label, shown to the annotator."""
    charset: Slug | None
    options: tuple[Option, ...] = ()
    crop: RelativePath
    crop_sha256: str
    assigned_to: Annotated[tuple[OpaqueId, ...], Field(min_length=1)]
    """Annotators who must label this task (two for double annotation)."""


class Bundle(StrictModel):
    bundle_id: OpaqueId
    source_dataset: str
    provenance: Literal["synthetic", "real-controlled"]
    guide_version: SemVer
    created_at: AwareDatetime
    form_dirs: dict[str, str]
    """Form key → directory name of the Form Definition (for building truth later)."""
    items: tuple[ScanItem, ...]
    tasks: tuple[Task, ...]
    masked: dict[str, tuple[FieldName, ...]] = Field(default_factory=dict)
    """Item → fields masked by pseudonymization (not labeled; excluded from scoring)."""


class LabelEvent(StrictModel):
    """One line of an annotator's append-only label log."""

    task_id: OpaqueId
    annotator: OpaqueId
    role: Literal["annotator", "adjudicator"] = "annotator"
    value: FieldValue
    markers: tuple[Marker, ...] = ()
    at: AwareDatetime
    duration_ms: Annotated[int, Field(ge=0)]
    guide_version: SemVer
