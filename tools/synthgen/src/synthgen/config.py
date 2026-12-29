"""Per-form generator configuration (``synth.yaml`` next to ``form.yaml``)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import Field

from ocricr.core.schemas.common import FieldName, Probability, Slug, StrictModel


class FieldGenerator(StrictModel):
    generator: Slug
    params: dict[str, Any] = Field(default_factory=dict)
    empty_rate: Probability | None = None
    """Overrides the default for optional fields; ignored for required fields."""


class EdgeCaseRates(StrictModel):
    """How often each real-world problem from BUILD_PLAN §4.4 is injected (0 disables it)."""

    strike_through: Probability = 0.02
    """Per text or boxed field: a wrong word or character crossed out, the right one written."""
    overwrite: Probability = 0.02
    """Per boxed field: one character written over a wrong one."""
    outside_box: Probability = 0.03
    """Per text or boxed field: writing too large or shifted across the box lines."""
    scribbled_checkbox: Probability = 0.02
    """Per checkbox or radio group: a tick scribbled out (cancelled)."""
    bangla_text: Probability = 0.01
    """Per free-text Latin field: written in Bangla instead of English."""
    missing_required: Probability = 0.01
    """Per required field: left empty anyway."""
    stamp: Probability = 0.1
    """Per form page: a bank stamp overlapping fields."""
    blank_back: Probability = 0.3
    """Per document: scanned duplex, with blank back pages."""
    attachment: Probability = 0.1
    """Per document: a stapled attachment page (synthetic ID copy)."""
    page_order_swapped: Probability = 0.05
    """Per document: form pages scanned in the wrong order."""
    missing_page: Probability = 0.02
    """Per document: the last form page is missing."""

    @classmethod
    def none(cls) -> EdgeCaseRates:
        return cls.model_validate({name: 0.0 for name in cls.model_fields})


class SheetCaseRates(StrictModel):
    """How often an instruction sheet asks the writer for each problem (per sheet; a sheet never
    asks for more than two). Names match ``synthgen.sheets.SheetCase``."""

    strike_through: Probability = 0.15
    overwrite: Probability = 0.1
    outside_box: Probability = 0.15
    cross_tick: Probability = 0.15
    scribbled_checkbox: Probability = 0.15
    bangla_text: Probability = 0.1

    @classmethod
    def none(cls) -> SheetCaseRates:
        return cls.model_validate({name: 0.0 for name in cls.model_fields})


class SynthConfig(StrictModel):
    reference_date: date
    default_empty_rate: Probability = 0.3
    presence_rate: Probability = 0.97
    """Share of required photo/signature fields actually present."""
    fields: dict[FieldName, FieldGenerator] = Field(default_factory=dict)
    max_attempts: Annotated[int, Field(ge=1, le=100)] = 20
    """Retries when a generated value does not fit its field."""
    edge_cases: EdgeCaseRates = EdgeCaseRates()
    sheet_cases: SheetCaseRates = SheetCaseRates()


def load_config(path: Path) -> SynthConfig:
    return SynthConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
