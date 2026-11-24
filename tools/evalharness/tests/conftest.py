"""Fast fixtures: ground truth built directly in the result schema (no images needed)."""

import random
import shutil
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import pytest

from ocricr.core.ids import DocumentId, PageId, TenantId
from ocricr.core.schemas.dataset import (
    DatasetItem,
    DatasetManifest,
    DatasetProvenance,
    FileRef,
    Split,
)
from ocricr.core.schemas.formdef import FieldType, FormDefinition, load_form_definition
from ocricr.core.schemas.lifecycle import DocumentState, FieldState
from ocricr.core.schemas.result import (
    DocumentResult,
    FieldResult,
    FieldValue,
    FinalValue,
    PageResult,
    RuleActor,
    StateChange,
)

REPO = Path(__file__).resolve().parents[3]
MINI_FORM = REPO / "backend" / "tests" / "fixtures" / "schemas" / "v0.1" / "form-definition.yaml"
AT = datetime(2026, 1, 1, tzinfo=UTC)
TRUTH = RuleActor(rule="test")
SPLITS = [Split.TRAIN, Split.DEV, Split.CALIBRATION, Split.TEST]


def _value(kind: FieldType, rng: random.Random, name: str) -> tuple[FieldValue, FieldValue]:
    if kind in {FieldType.CHECKBOX, FieldType.SIGNATURE, FieldType.PHOTO}:
        ticked = rng.random() < 0.7
        return ticked, ticked
    if kind is FieldType.RADIO_GROUP:
        option = rng.choice(["savings", "current"])
        return option, option
    if kind is FieldType.DATE:
        d, m, y = rng.randint(10, 28), rng.randint(10, 12), rng.randint(1950, 2000)
        return f"{d}{m}{y}", f"{y}-{m}-{d}"
    if name == "applicant_name":
        if rng.random() < 0.1:
            return "রহিম উদ্দিন", "রহিম উদ্দিন"
        name_value = rng.choice(["Rahim Uddin", "Fatema Khan", "Karim Das"])
        return name_value, name_value.upper()
    digits = "".join(str(rng.randint(0, 9)) for _ in range(rng.choice([10, 13, 17])))
    return digits, digits


def write_dataset(root: Path, count: int, seed: int = 0, provenance: str = "synthetic") -> Path:
    """A dataset of ``count`` documents of the mini form; returns the manifest path."""
    rng = random.Random(seed)
    form: FormDefinition = load_form_definition(MINI_FORM)
    forms_dir = root / "forms" / "mini"
    forms_dir.mkdir(parents=True)
    shutil.copy(MINI_FORM, forms_dir / "form.yaml")
    items = []
    for i in range(count):
        item_id = f"d{i:05d}"
        page = PageResult(
            page_id=PageId.new(),
            source_index=0,
            role="form_page",
            form_page=1,
            image_key="p.png",
            image_sha256="0" * 64,
            width_px=10,
            height_px=10,
        )
        fields = []
        for f in form.fields:
            value, normalized = _value(f.type, rng, f.name)
            fields.append(
                FieldResult(
                    name=f.name,
                    state=FieldState.FINAL,
                    final=FinalValue(value=value, normalized=normalized, produced_by=TRUTH, at=AT),
                )
            )
        chain = [
            None,
            DocumentState.RECEIVED,
            DocumentState.PREPROCESSED,
            DocumentState.CLASSIFIED,
            DocumentState.EXTRACTED,
            DocumentState.VERIFIED,
        ]
        truth = DocumentResult(
            schema_version="0.1.0",
            document_id=DocumentId.new(),
            tenant_id=TenantId.new(),
            state=DocumentState.VERIFIED,
            history=tuple(
                StateChange(from_state=a, to_state=b, at=AT) for a, b in pairwise(chain) if b
            ),
            pages=(page,),
            fields=tuple(fields),
        )
        rel = f"items/{item_id}/truth.json"
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(truth.model_dump_json(), "utf-8")
        writer = i % 8
        items.append(
            DatasetItem(
                item_id=item_id,
                split=SPLITS[min(writer // 2, 3)],
                group_key=f"w{writer}",
                form_id=form.form_id,
                form_version=form.version,
                pages=(FileRef(path=f"items/{item_id}/p.png", sha256="0" * 64),),
                ground_truth=FileRef(path=rel, sha256="0" * 64),
            )
        )
    prov = DatasetProvenance(provenance)
    manifest = DatasetManifest(
        schema_version="0.1.0",
        dataset_id="test",
        version="1.0.0",
        provenance=prov,
        created_at=AT,
        generator="test" if prov is DatasetProvenance.SYNTHETIC else None,
        labeling_guide_version="1.0.0" if prov is DatasetProvenance.REAL_CONTROLLED else None,
        items=tuple(items),
    )
    path = root / "manifest.json"
    path.write_text(manifest.model_dump_json(), "utf-8")
    return path


@pytest.fixture
def dataset(tmp_path: Path) -> Path:
    return write_dataset(tmp_path, 40)
