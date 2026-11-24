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


class SynthConfig(StrictModel):
    reference_date: date
    default_empty_rate: Probability = 0.3
    presence_rate: Probability = 0.97
    """Share of required photo/signature fields actually present."""
    fields: dict[FieldName, FieldGenerator] = Field(default_factory=dict)
    max_attempts: Annotated[int, Field(ge=1, le=100)] = 20
    """Retries when a generated value does not fit its field."""


def load_config(path: Path) -> SynthConfig:
    return SynthConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
