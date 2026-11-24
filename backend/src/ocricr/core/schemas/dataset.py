"""Dataset manifest v0.1 for synthetic sets and golden sets (Phase 0 plan §4.3, §4.8).

A manifest lists items by opaque ID with file hashes, split and grouping key. It never contains
names, identifiers or other values from documents, so manifests of real datasets may be kept in git
while the images and labels stay in the controlled environment.
"""

from __future__ import annotations

from collections import Counter
from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, Field, model_validator

from ocricr.core.schemas.common import (
    OpaqueId,
    RelativePath,
    SchemaVersion,
    SemVer,
    Sha256Hex,
    Slug,
    StrictModel,
)


class DatasetProvenance(StrEnum):
    SYNTHETIC = "synthetic"
    REAL_CONTROLLED = "real-controlled"
    """Real documents; files exist only inside the controlled environment."""


class Split(StrEnum):
    TRAIN = "train"
    DEV = "dev"
    CALIBRATION = "calibration"
    TEST = "test"


class FileRef(StrictModel):
    path: RelativePath
    sha256: Sha256Hex


class DatasetItem(StrictModel):
    item_id: OpaqueId
    split: Split
    group_key: OpaqueId
    """Writer/branch group (synthetic: generator writer style). A group never spans two splits."""
    form_id: Slug
    form_version: SemVer
    pages: Annotated[tuple[FileRef, ...], Field(min_length=1)]
    ground_truth: FileRef
    """Expected result in the canonical result schema."""


class DatasetManifest(StrictModel):
    schema_version: SchemaVersion
    dataset_id: Slug
    version: SemVer
    provenance: DatasetProvenance
    description: Annotated[str, Field(max_length=2000)] = ""
    created_at: AwareDatetime
    generator: Annotated[str, Field(min_length=1, max_length=500)] | None = None
    """How synthetic data was made (command and seed). Required for synthetic datasets."""
    labeling_guide_version: SemVer | None = None
    """Required for real datasets."""
    items: Annotated[tuple[DatasetItem, ...], Field(min_length=1)]

    def split_counts(self) -> dict[Split, int]:
        counts = Counter(i.split for i in self.items)
        return {s: counts.get(s, 0) for s in Split}

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ids = [i.item_id for i in self.items]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate item ids")
        group_splits: dict[str, Split] = {}
        for item in self.items:
            seen = group_splits.setdefault(item.group_key, item.split)
            if seen is not item.split:
                raise ValueError(
                    f"group {item.group_key!r} appears in splits {seen} and {item.split}: "
                    "splits must be by writer/branch group, never random"
                )
        if self.provenance is DatasetProvenance.SYNTHETIC and self.generator is None:
            raise ValueError("synthetic datasets must record their generator")
        if (
            self.provenance is DatasetProvenance.REAL_CONTROLLED
            and self.labeling_guide_version is None
        ):
            raise ValueError("real datasets must record the labeling guide version")
        return self
