"""Four-corner manual alignment (ADR 0040)."""

from __future__ import annotations

import numpy as np
import pytest

from ocricr.pipeline.api import ManualError, corner_homography

PAGE = (210.0, 297.0)
SCAN = (2480, 3508)


def apply(h: np.ndarray, x: float, y: float) -> tuple[float, float]:
    u, v, w = h @ np.array([x, y, 1.0])
    return u / w, v / w


def test_the_corners_map_to_the_template_corners() -> None:
    corners = [(40.0, 60.0), (2420.0, 30.0), (2460.0, 3470.0), (20.0, 3490.0)]
    h = corner_homography(corners, PAGE, SCAN)
    for (x, y), (u, v) in zip([(0, 0), (210, 0), (210, 297), (0, 297)], corners, strict=True):
        assert apply(h, x, y) == pytest.approx((u, v), abs=1e-6)
    # the middle of the page lands inside the quadrilateral
    mid = apply(h, 105, 148.5)
    assert 1000 < mid[0] < 1500
    assert 1500 < mid[1] < 2000


def test_a_straight_scan_gives_a_plain_scale() -> None:
    h = corner_homography([(0, 0), (2480, 0), (2480, 3508), (0, 3508)], PAGE, SCAN)
    assert h / h[2, 2] == pytest.approx(np.diag([2480 / 210, 3508 / 297, 1.0]), abs=1e-9)


@pytest.mark.parametrize(
    ("corners", "code"),
    [
        ([(0, 0), (10, 0), (10, 10)], "four_corners_required"),
        ([(0, 0), (2480, 0), (2480, 3508), (0, 9000)], "corners_outside_scan"),
        ([(0, 0), (0, 3508), (2480, 3508), (2480, 0)], "corners_not_clockwise"),
        ([(0, 0), (2480, 3508), (2480, 0), (0, 3508)], "corners_not_clockwise"),
        ([(0, 0), (500, 0), (500, 500), (0, 500)], "corners_too_close"),
        ([(0, 0), (float("nan"), 0), (2480, 3508), (0, 3508)], "corners_invalid"),
    ],
)
def test_bad_corners_are_refused(corners: list[tuple[float, float]], code: str) -> None:
    with pytest.raises(ManualError) as caught:
        corner_homography(corners, PAGE, SCAN)
    assert (caught.value.status, caught.value.code) == (422, code)
