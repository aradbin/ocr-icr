"""Form Definition v0.1: a declarative, versioned description of one form version.

A Form Definition says how to recognize a form, where each field is, what kind of field it is, how
to normalize and validate it, how sensitive it is, and how strictly it must be verified
(BUILD_PLAN §4.2 item 1). Coordinates are millimetres on the template page (ADR 0006).

Stored as YAML; load with ``load_form_definition``.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final, Literal, Self

import yaml
from pydantic import Field, StringConstraints, model_validator

from ocricr.core.schemas.common import (
    FieldName,
    LocalizedText,
    NfcText,
    PageSize,
    Probability,
    Rect,
    RelativePath,
    SchemaVersion,
    SemVer,
    Sha256Hex,
    Slug,
    StrictModel,
)

MAX_YAML_BYTES: Final = 1_000_000

type JsonScalar = str | int | float | bool | None


class FieldType(StrEnum):
    CHAR_BOXES = "char_boxes"
    TEXT_LINE = "text_line"
    CHECKBOX = "checkbox"
    RADIO_GROUP = "radio_group"
    DATE = "date"
    SIGNATURE = "signature"
    PHOTO = "photo"


class Script(StrEnum):
    LATIN = "latin"
    BENGALI = "bengali"
    MIXED = "mixed"
    NONE = "none"
    """For checkboxes and presence fields."""


class Charset(StrEnum):
    DIGITS = "digits"
    LATIN_UPPER = "latin_upper"
    LATIN_UPPER_DIGITS = "latin_upper_digits"
    LATIN_TEXT = "latin_text"
    """Latin letters, digits, space and common punctuation."""
    ANY = "any"


class Criticality(StrEnum):
    CRITICAL = "critical"
    STANDARD = "standard"


class PiiClass(StrEnum):
    """Data classification driving masking, retention and export rules (BUILD_PLAN §5.2)."""

    NONE = "none"
    PERSONAL = "personal"
    CONTACT = "contact"
    GOVERNMENT_ID = "government_id"
    FINANCIAL = "financial"
    BIOMETRIC = "biometric"


class VerificationMode(StrEnum):
    AUTO = "auto"
    """Auto-accept when calibrated confidence meets the accuracy target and validators pass."""
    ALWAYS_REVIEW = "always_review"
    DOUBLE_REVIEW = "double_review"
    """Two independent reviewers must agree (critical fields, BUILD_PLAN §3)."""


class PluginRef(StrictModel):
    """Reference to a normalizer or validator plugin with parameters."""

    name: Slug
    params: dict[Slug, JsonScalar | list[JsonScalar]] = Field(default_factory=dict)


class CharBoxesSpec(StrictModel):
    type: Literal[FieldType.CHAR_BOXES] = FieldType.CHAR_BOXES
    count: Annotated[int, Field(ge=1, le=64)]
    boxes: tuple[Rect, ...] | None = None
    """Explicit box positions; if omitted, the region is split into ``count`` equal boxes."""

    @model_validator(mode="after")
    def _boxes_match_count(self) -> Self:
        if self.boxes is not None and len(self.boxes) != self.count:
            raise ValueError("number of explicit boxes must equal count")
        return self


class TextLineSpec(StrictModel):
    type: Literal[FieldType.TEXT_LINE] = FieldType.TEXT_LINE
    max_length: Annotated[int, Field(ge=1, le=1000)] | None = None


class CheckboxSpec(StrictModel):
    type: Literal[FieldType.CHECKBOX] = FieldType.CHECKBOX


class RadioOption(StrictModel):
    value: Slug
    label: LocalizedText
    region: Rect
    """The tick box of this option."""


class RadioGroupSpec(StrictModel):
    type: Literal[FieldType.RADIO_GROUP] = FieldType.RADIO_GROUP
    options: Annotated[tuple[RadioOption, ...], Field(min_length=2, max_length=32)]

    @model_validator(mode="after")
    def _unique_values(self) -> Self:
        values = [o.value for o in self.options]
        if len(set(values)) != len(values):
            raise ValueError("radio option values must be unique")
        return self


class DateSpec(StrictModel):
    type: Literal[FieldType.DATE] = FieldType.DATE
    layout: Literal["char_boxes", "text"]
    box_count: Annotated[int, Field(ge=6, le=10)] | None = None
    order: Literal["dmy"] = "dmy"
    calendar: Literal["gregorian"] = "gregorian"
    """Bangla calendar (Bangabda) dates are added in Phase 7."""

    @model_validator(mode="after")
    def _boxes_for_box_layout(self) -> Self:
        if (self.layout == "char_boxes") != (self.box_count is not None):
            raise ValueError("box_count is required for char_boxes layout and only for it")
        return self


class PresenceSpec(StrictModel):
    """Signature or photo: the MVP crops, stores and detects presence; it does not read them."""

    type: Literal[FieldType.SIGNATURE, FieldType.PHOTO]


type FieldSpec = Annotated[
    CharBoxesSpec | TextLineSpec | CheckboxSpec | RadioGroupSpec | DateSpec | PresenceSpec,
    Field(discriminator="type"),
]

_TEXT_TYPES: Final = {FieldType.CHAR_BOXES, FieldType.TEXT_LINE, FieldType.DATE}
_PRESENCE_TYPES: Final = {FieldType.SIGNATURE, FieldType.PHOTO}


class FieldDef(StrictModel):
    name: FieldName
    label: LocalizedText
    page: Annotated[int, Field(ge=1)]
    region: Rect
    spec: FieldSpec
    script: Script
    charset: Charset | None = None
    required: bool = False
    criticality: Criticality = Criticality.STANDARD
    pii: PiiClass
    verification: VerificationMode = VerificationMode.AUTO
    accuracy_target: Probability | None = None
    """Overrides the form-level target for this field's criticality."""
    normalizers: tuple[PluginRef, ...] = ()
    validators: tuple[PluginRef, ...] = ()
    group: Slug | None = None
    """Fields with the same group are reviewed together (e.g. ``nominee``)."""
    card_fields: Annotated[tuple[FieldName, ...], Field(max_length=4)] = ()
    """Fields of an identity card copied behind the form that state the same value, e.g.
    ``[nid_number, old_nid_number]``. The first one read is offered to the first person who keys
    the field; a value equal to none of them is pointed out. Fields of one ``group`` belong to one
    card holder."""

    @property
    def type(self) -> FieldType:
        return FieldType(self.spec.type)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        kind = self.type
        if kind in _TEXT_TYPES:
            if self.script is Script.NONE:
                raise ValueError(f"{kind} fields need a script")
            if kind is not FieldType.DATE and self.charset is None:
                raise ValueError(f"{kind} fields need a charset")
        else:
            if self.script is not Script.NONE or self.charset is not None:
                raise ValueError(f"{kind} fields take script 'none' and no charset")
        if self.card_fields and kind not in _TEXT_TYPES:
            raise ValueError("only text and date fields can be compared with a card")
        if len(set(self.card_fields)) != len(self.card_fields):
            raise ValueError("card fields must be unique")
        if kind in _PRESENCE_TYPES and self.pii is not PiiClass.BIOMETRIC:
            raise ValueError("signature and photo fields are biometric data (pii: biometric)")
        spec = self.spec
        if isinstance(spec, CharBoxesSpec) and not all(
            self.region.contains(b) for b in spec.boxes or ()
        ):
            raise ValueError("char boxes must lie inside the field region")
        if isinstance(spec, RadioGroupSpec) and not all(
            self.region.contains(o.region) for o in spec.options
        ):
            raise ValueError("radio option boxes must lie inside the field region")
        return self


class Anchor(StrictModel):
    """A fixed printed mark used to register scans to the template."""

    id: Slug
    kind: Literal["corner_mark", "qr_code", "printed_text", "line"]
    region: Rect
    text: Annotated[NfcText, Field(min_length=1, max_length=200)] | None = None
    """What a ``printed_text`` anchor says, e.g. ``Date of Birth``. Cards are recognized and their
    fields placed by such labels."""

    @model_validator(mode="after")
    def _text_is_printed(self) -> Self:
        if self.text is not None and self.kind != "printed_text":
            raise ValueError("only printed_text anchors have a text")
        return self


class TemplateImage(StrictModel):
    """Reference rendering of a blank page, relative to the Form Definition file."""

    path: RelativePath
    sha256: Sha256Hex
    dpi: Annotated[int, Field(ge=150, le=1200)]


class BarcodeValue(StrictModel):
    """One value to take out of a barcode. Everything the definition does not name is dropped."""

    key: Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,15}$")]
    name: FieldName
    """The field it belongs to, or a name of its own for a value that is not printed."""
    kind: Literal["text", "digits", "date"]
    pii: PiiClass


class BarcodeDef(StrictModel):
    """A two-dimensional barcode that repeats printed values (identity cards)."""

    page: Annotated[int, Field(ge=1)]
    symbology: Literal["pdf417"]
    layout: Literal["tags", "prefixes"]
    """``tags``: ``<key>value</key>``. ``prefixes``: ``KEYvalue KEYvalue``."""
    values: Annotated[tuple[BarcodeValue, ...], Field(min_length=1, max_length=20)]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        for used in ([v.key for v in self.values], [v.name for v in self.values]):
            if len(set(used)) != len(used):
                raise ValueError("barcode keys and names must be unique")
        return self


class PageDef(StrictModel):
    number: Annotated[int, Field(ge=1)]
    size_mm: PageSize
    template: TemplateImage | None = None
    anchors: tuple[Anchor, ...] = ()
    required: bool = True


class Identification(StrictModel):
    """Hints for recognizing this form version: QR code first, then printed title text."""

    qr_payload: Annotated[NfcText, Field(min_length=1, max_length=200)] | None = None
    title_text: tuple[Annotated[NfcText, Field(min_length=1, max_length=200)], ...] = ()

    @model_validator(mode="after")
    def _has_a_hint(self) -> Self:
        if self.qr_payload is None and not self.title_text:
            raise ValueError("give at least one identification hint (qr_payload or title_text)")
        return self


class AccuracyTargets(StrictModel):
    """Required accuracy of auto-accepted values by criticality (BUILD_PLAN §2.6, provisional)."""

    critical: Probability
    standard: Probability


class CrossFieldRule(StrictModel):
    id: Slug
    validator: PluginRef
    fields: Annotated[tuple[FieldName, ...], Field(min_length=2)]


class FormDefinition(StrictModel):
    schema_version: SchemaVersion
    form_id: Slug
    """Stable identity of the form across versions, e.g. ``demo_bank.aof``."""
    version: SemVer
    title: LocalizedText
    document_type: Slug
    identification: Identification
    accuracy_targets: AccuracyTargets
    qa_sample_rate: Probability = 0.02
    """Share of auto-accepted fields sent to random QA review (BUILD_PLAN §3)."""
    pages: Annotated[tuple[PageDef, ...], Field(min_length=1, max_length=50)]
    fields: Annotated[tuple[FieldDef, ...], Field(min_length=1, max_length=1000)]
    cross_field_rules: tuple[CrossFieldRule, ...] = ()
    barcodes: Annotated[tuple[BarcodeDef, ...], Field(max_length=4)] = ()

    @property
    def key(self) -> str:
        return f"{self.form_id}@{self.version}"

    def field(self, name: str) -> FieldDef:
        for f in self.fields:
            if f.name == name:
                return f
        raise KeyError(name)

    def page(self, number: int) -> PageDef:
        return self.pages[number - 1]

    def accuracy_target(self, field: FieldDef) -> float:
        if field.accuracy_target is not None:
            return field.accuracy_target
        return getattr(self.accuracy_targets, field.criticality.value)  # type: ignore[no-any-return]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if [p.number for p in self.pages] != list(range(1, len(self.pages) + 1)):
            raise ValueError("pages must be numbered 1..n in order")
        names = [f.name for f in self.fields]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            raise ValueError(f"duplicate field names: {duplicates}")
        for page in self.pages:
            ids = [a.id for a in page.anchors]
            if len(set(ids)) != len(ids):
                raise ValueError(f"duplicate anchor ids on page {page.number}")
            if not all(page.size_mm.bounds().contains(a.region) for a in page.anchors):
                raise ValueError(f"anchor outside page {page.number}")
        for f in self.fields:
            if f.page > len(self.pages):
                raise ValueError(f"field {f.name!r} refers to missing page {f.page}")
            if not self.page(f.page).size_mm.bounds().contains(f.region):
                raise ValueError(f"field {f.name!r} region lies outside page {f.page}")
        if any(b.page > len(self.pages) for b in self.barcodes):
            raise ValueError("a barcode refers to a missing page")
        known = set(names)
        for rule in self.cross_field_rules:
            missing = sorted(set(rule.fields) - known)
            if missing:
                raise ValueError(f"cross-field rule {rule.id!r} refers to unknown fields {missing}")
        return self


def parse_form_definition(text: str) -> FormDefinition:
    """Parse YAML text (safe loader only) into a validated FormDefinition."""
    if len(text.encode("utf-8")) > MAX_YAML_BYTES:
        raise ValueError("form definition too large")
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError("form definition must be a YAML mapping")
    return FormDefinition.model_validate(data)


def load_form_definition(path: Path) -> FormDefinition:
    return parse_form_definition(path.read_text(encoding="utf-8"))
