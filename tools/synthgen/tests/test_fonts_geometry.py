import shutil
from pathlib import Path

import numpy as np
import pytest

from ocricr.core.schemas.common import Rect
from synthgen import fonts
from synthgen.geometry import (
    apply,
    mm_to_px,
    pt_to_px,
    rect_corners_mm,
    rect_px,
    scale_matrix,
    split_boxes,
)


def test_registry_has_every_role_with_verified_hashes() -> None:
    registry = fonts.registry()
    assert len(registry) == 13
    assert {s.role for s in registry.values()} == {
        "printed",
        "handwriting_latin",
        "handwriting_bengali",
    }
    assert len(fonts.by_role("handwriting_latin")) == 9
    assert len(fonts.by_role("handwriting_bengali")) == 2
    assert fonts.load("lato", 40).size == 40


def test_tampered_font_is_rejected(tmp_path: Path) -> None:
    shutil.copytree(fonts.FONTS_DIR, tmp_path / "fonts")
    target = tmp_path / "fonts" / "lato" / "Lato-Regular.ttf"
    target.write_bytes(target.read_bytes() + b"\0")
    with pytest.raises(fonts.FontIntegrityError, match="SHA-256"):
        fonts.registry(tmp_path / "fonts")


def test_font_without_license_file_is_rejected(tmp_path: Path) -> None:
    shutil.copytree(fonts.FONTS_DIR, tmp_path / "fonts")
    (tmp_path / "fonts" / "galada" / "OFL.txt").unlink()
    with pytest.raises(fonts.FontIntegrityError, match="OFL"):
        fonts.registry(tmp_path / "fonts")


def test_unit_conversions() -> None:
    assert mm_to_px(25.4, 300) == pytest.approx(300)
    assert pt_to_px(72, 300) == 300
    assert rect_px(Rect(x=25.4, y=0, width=25.4, height=2.54), 300) == (300, 0, 600, 30)


def test_split_boxes_tiles_region() -> None:
    boxes = split_boxes(Rect(x=10, y=5, width=60, height=7), 10)
    assert len(boxes) == 10
    assert boxes[0].x == 10
    assert boxes[-1].right == pytest.approx(70)
    assert all(b.width == pytest.approx(6) for b in boxes)


def test_homography_application() -> None:
    corners = rect_corners_mm(Rect(x=0, y=0, width=25.4, height=50.8))
    projected = apply(scale_matrix(300), corners)
    np.testing.assert_allclose(projected, [[0, 0], [300, 0], [300, 600], [0, 600]])
