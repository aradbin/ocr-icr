"""Field presets: the rules proposed for a field from its printed label (``presets.yaml``)."""

from __future__ import annotations

import re
from functools import cache
from importlib.resources import files
from typing import Literal

import yaml
from pydantic import Field

from ocricr.core.schemas.common import Slug, StrictModel
from ocricr.core.schemas.formdef import Charset, PiiClass, PluginRef, Script

type Kind = Literal["char_boxes", "text_line", "checkbox", "radio", "date", "signature", "photo"]
KINDS: tuple[str, ...] = (
    "char_boxes",
    "text_line",
    "checkbox",
    "radio",
    "date",
    "signature",
    "photo",
)


class Preset(StrictModel):
    kinds: tuple[Kind, ...]
    match: tuple[str, ...] = ()
    """Empty: the default for its kinds."""
    charset: Charset | None = None
    script: Script = Script.LATIN
    """For written fields; only ``latin`` ones are read automatically."""
    critical: bool = False
    pii: PiiClass
    normalizers: tuple[PluginRef, ...] = ()
    validators: tuple[PluginRef, ...] = ()


class Presets(StrictModel):
    presets: dict[Slug, Preset] = Field(min_length=1)
    option_sets: tuple[tuple[str, ...], ...] = ()

    def propose(self, kind: str, label: str) -> str:
        """The first preset that fits; defaults (no ``match``) only when no words match."""
        fitting = [(n, p) for n, p in self.presets.items() if kind in p.kinds]
        for name, preset in fitting:
            if any(re.search(pattern, label, re.IGNORECASE) for pattern in preset.match):
                return name
        return next((n for n, p in fitting if not p.match), fitting[0][0])

    def exclusive(self, labels: list[str]) -> bool:
        wanted = [label.lower() for label in labels]
        return len(set(wanted)) == len(wanted) and any(
            set(wanted) <= set(options) for options in self.option_sets
        )


@cache
def load_presets() -> Presets:
    text = files("formsetup").joinpath("presets.yaml").read_text(encoding="utf-8")
    return Presets.model_validate(yaml.safe_load(text))
