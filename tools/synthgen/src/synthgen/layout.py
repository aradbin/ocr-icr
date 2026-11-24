"""Decorations for rendering a fictional form's blank template: titles, sections, paragraphs.

Real forms get their template image by scanning a blank form; only fictional forms are rendered, so
this file format lives in the generator, not in ``ocricr``. Field boxes, labels, anchors and the QR
code come from the Form Definition itself; ``layout.yaml`` adds everything else.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import Field

from ocricr.core.schemas.common import Millimetres, Rect, StrictModel


class TextItem(StrictModel):
    kind: Literal["text"] = "text"
    x: Millimetres
    y: Millimetres
    """Top of the text line."""
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    size_pt: Annotated[float, Field(gt=3, le=48)] = 9.0
    bold: bool = False
    max_width_mm: Annotated[float, Field(gt=0)] | None = None
    """Wrap text to this width."""


class LineItem(StrictModel):
    kind: Literal["line"] = "line"
    x1: Millimetres
    y1: Millimetres
    x2: Millimetres
    y2: Millimetres
    width_mm: Annotated[float, Field(gt=0, le=3)] = 0.3


class FrameItem(StrictModel):
    kind: Literal["frame"] = "frame"
    rect: Rect
    width_mm: Annotated[float, Field(gt=0, le=3)] = 0.3


type LayoutItem = Annotated[TextItem | LineItem | FrameItem, Field(discriminator="kind")]


class PageLayout(StrictModel):
    number: Annotated[int, Field(ge=1)]
    items: tuple[LayoutItem, ...] = ()


class Layout(StrictModel):
    printed_font: str = "lato"
    printed_font_bold: str = "lato_bold"
    label_size_pt: Annotated[float, Field(gt=3, le=24)] = 7.5
    pages: tuple[PageLayout, ...]


def load_layout(path: Path) -> Layout:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Layout.model_validate(data)
