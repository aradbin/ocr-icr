"""Millimetre ↔ pixel conversion and homographies (Form Definition coordinates are mm, ADR 0006)."""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

from ocricr.core.schemas.common import Rect

MM_PER_INCH = 25.4

type Matrix = npt.NDArray[np.float64]


def mm_to_px(mm: float, dpi: int) -> float:
    return mm * dpi / MM_PER_INCH


def pt_to_px(points: float, dpi: int) -> int:
    return round(points * dpi / 72)


def rect_px(rect: Rect, dpi: int) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) in whole pixels."""
    return (
        round(mm_to_px(rect.x, dpi)),
        round(mm_to_px(rect.y, dpi)),
        round(mm_to_px(rect.right, dpi)),
        round(mm_to_px(rect.bottom, dpi)),
    )


def scale_matrix(dpi: int) -> Matrix:
    """Homography from template millimetres to template-image pixels."""
    s = dpi / MM_PER_INCH
    return np.array([[s, 0.0, 0.0], [0.0, s, 0.0], [0.0, 0.0, 1.0]])


def apply(matrix: Matrix, points: npt.ArrayLike) -> npt.NDArray[np.float64]:
    """Apply a 3x3 homography to an (N, 2) array of points."""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    homogeneous = np.hstack([pts, np.ones((len(pts), 1))]) @ matrix.T
    return homogeneous[:, :2] / homogeneous[:, 2:3]


def rect_corners_mm(rect: Rect) -> npt.NDArray[np.float64]:
    """Corners clockwise from top-left."""
    return np.array(
        [[rect.x, rect.y], [rect.right, rect.y], [rect.right, rect.bottom], [rect.x, rect.bottom]]
    )


def split_boxes(rect: Rect, count: int) -> list[Rect]:
    """Split a char-box region into ``count`` equal boxes, left to right."""
    width = rect.width / count
    return [
        Rect(x=rect.x + i * width, y=rect.y, width=width, height=rect.height) for i in range(count)
    ]
