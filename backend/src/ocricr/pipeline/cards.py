"""Find identity cards on a scanned page and measure how they lie (docs/plans/nid-cards.md, step 2).

A card copy can sit anywhere on the page, turned and enlarged, front and back together. For each
card the result is a homography from card millimetres to scan pixels, as registration gives for
forms (ADR 0024), so cropping works the same way.

1. **Blobs.** Marks closer than ``JOIN_MM`` belong together. A blob with a card's proportions is a
   candidate; a page of text or a photo is not.
2. **Edges.** Along each side the outermost marks are fitted with a straight line. The four lines
   meet in the card's corners, which also handles slight keystone.
3. **Support:** the share of each side that lies on its line. A card is accepted when even its
   weakest side is well supported. Anything else is left for a person: a card whose edge the copier
   lost can't be measured from its print alone.

A card looks the same upside down here. Which way up it is, its side and its type come from what is
printed on it. NumPy and Pillow only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

import numpy as np
from numpy.typing import NDArray

from ocricr.core.schemas.common import PageSize
from ocricr.pipeline.quality import Gray, resample
from ocricr.pipeline.registration import Matrix, apply, fit_transform

type Points = NDArray[np.float64]

ID1_CARD: Final = PageSize(width=85.6, height=54.0)
"""The size of bank and identity cards (ISO/IEC 7810 ID-1)."""
BLOB_DPI: Final = 50.0
EDGE_DPI: Final = 150.0
DARK_LEVELS: Final = (160, 200, 225)
"""What counts as a mark on a normalized page. A faint outline needs a high level and a noisy scan a
low one, so every level is tried and the best-supported result for each place is kept."""
JOIN_MM: Final = 3.0
ENLARGEMENT: Final = (0.8, 1.65)
"""Smallest and largest copy of a card considered; photocopies are often enlarged."""
PROPORTION_TOLERANCE: Final = 0.06
STREAK_SHARE: Final = 0.6
"""A pixel column with marks over more of the page's height than this is a scanner streak."""
EDGE_SEARCH_MM: Final = 1.5
EDGE_TOLERANCE_MM: Final = 0.3
MIN_SUPPORT: Final = 0.6
"""Provisional: chosen on synthetic cards, checked on real ones in plan step 6."""


@dataclass(frozen=True, slots=True)
class FoundCard:
    homography: Matrix
    """Card millimetres → scan pixels (3x3), up to a half turn."""
    support: float
    """Share of the weakest side that lies on its fitted line."""
    enlargement: float
    accepted: bool


def _any_in_block(mask: NDArray[np.bool_], size: int) -> NDArray[np.bool_]:
    height, width = mask.shape
    padded = np.pad(mask, ((0, -height % size), (0, -width % size)))
    rows, cols = padded.shape[0] // size, padded.shape[1] // size
    return padded.reshape(rows, size, cols, size).any(axis=(1, 3))


def _count_around(mask: NDArray[np.bool_], reach: int) -> NDArray[np.int32]:
    """Marks in the square of ``2 * reach + 1`` pixels around each pixel."""
    counts = mask.astype(np.int32)
    size = 2 * reach + 1
    for axis in (0, 1):
        padding = [(reach + 1, reach) if a == axis else (0, 0) for a in (0, 1)]
        total = np.pad(counts, padding).cumsum(axis=axis, dtype=np.int32)
        high = np.take(total, range(size, total.shape[axis]), axis=axis)
        low = np.take(total, range(total.shape[axis] - size), axis=axis)
        counts = high - low
    return counts


def _blobs(mask: NDArray[np.bool_]) -> list[NDArray[np.int64]]:
    """Connected areas as (n, 2) arrays of x, y: runs per row, joined with a union-find."""
    parent: list[int] = []
    runs: list[tuple[int, int, int]] = []

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    previous: list[int] = []
    for y, row in enumerate(mask):
        steps = np.flatnonzero(np.diff(np.concatenate(([False], row, [False]))))
        current = []
        for x0, x1 in zip(steps[::2].tolist(), steps[1::2].tolist(), strict=True):
            index = len(runs)
            runs.append((y, x0, x1))
            parent.append(index)
            current.append(index)
            for other in previous:
                if runs[other][1] < x1 and x0 < runs[other][2]:
                    parent[root(other)] = root(index)
        previous = current
    grouped: dict[int, list[tuple[int, int, int]]] = {}
    for index, run in enumerate(runs):
        grouped.setdefault(root(index), []).append(run)
    return [
        np.concatenate(
            [np.stack([np.arange(x0, x1), np.full(x1 - x0, y)], axis=1) for y, x0, x1 in members]
        )
        for members in grouped.values()
    ]


def _axes(degrees: float) -> Points:
    a = math.radians(degrees)
    return np.array([[math.cos(a), math.sin(a)], [-math.sin(a), math.cos(a)]])


def _smallest_rectangle(points: Points) -> tuple[Points, float, float]:
    """Corners (clockwise, long side first), length and height of the smallest rectangle."""

    def box(degrees: float) -> tuple[float, Points, Points]:
        turned = points @ _axes(degrees).T
        low, high = turned.min(axis=0), turned.max(axis=0)
        return float(np.prod(high - low)), low, high

    coarse = min(np.arange(-45.0, 45.0, 1.0), key=lambda d: box(d)[0])
    best = float(min(np.arange(coarse - 1, coarse + 1.01, 0.1), key=lambda d: box(d)[0]))
    _, low, high = box(best)
    corners = np.array(
        [[low[0], low[1]], [high[0], low[1]], [high[0], high[1]], [low[0], high[1]]]
    ) @ _axes(best)
    width, height = (high - low).tolist()
    if height > width:
        return np.roll(corners, 1, axis=0), height, width
    return corners, width, height


def _fit_side(
    dark: NDArray[np.bool_], start: Points, end: Points, reach: int, tolerance: float
) -> tuple[Points, Points, float]:
    """The line through the outermost marks near one side: a point, a direction and its support.

    ``start`` to ``end`` runs clockwise, so the inside of the card is on the right-hand side.
    """
    along = end - start
    length = float(np.hypot(*along))
    along = along / length
    inward = np.array([-along[1], along[0]])
    # The rounded corners are left out.
    places = np.arange(0.06 * length, 0.94 * length, 1.0)
    depths = np.arange(-reach, reach + 1)
    grid = start + places[:, None, None] * along + depths[None, :, None] * inward
    xs = np.clip(np.round(grid[..., 0]).astype(int), 0, dark.shape[1] - 1)
    ys = np.clip(np.round(grid[..., 1]).astype(int), 0, dark.shape[0] - 1)
    hits = dark[ys, xs]
    seen = hits.any(axis=1)
    if seen.sum() < 10:
        return start, along, 0.0
    x, y = places[seen], depths[hits.argmax(axis=1)][seen].astype(float)
    # Every pair of a left and a right mark proposes a line; the best supported one wins.
    pick = np.linspace(0, len(x) - 1, min(60, len(x))).astype(int)
    left, right = pick[: len(pick) // 2], pick[len(pick) // 2 :]
    rise = (y[right][None, :] - y[left][:, None]) / (x[right][None, :] - x[left][:, None])
    offset = y[left][:, None] - rise * x[left][:, None]
    off = np.abs(rise[..., None] * x + offset[..., None] - y)
    i, j = np.unravel_index((off <= tolerance).sum(axis=-1).argmax(), rise.shape)
    near = off[i, j] <= tolerance
    slope, shift = np.polyfit(x[near], y[near], 1) if near.sum() > 1 else (rise[i, j], offset[i, j])
    direction = along + slope * inward
    support = float((np.abs(slope * x + shift - y) <= tolerance).sum() / len(places))
    return start + shift * inward, direction, support


def _meet(p: Points, u: Points, q: Points, v: Points) -> Points:
    t = np.linalg.solve(np.stack([u, -v], axis=1), q - p)[0]
    met: Points = p + t * u
    return met


def find_cards(page: Gray, dpi: float, size: PageSize = ID1_CARD) -> list[FoundCard]:
    """Cards on a normalized page (``quality.normalize``), from top to bottom."""
    work = resample(page, dpi, EDGE_DPI)
    kept: list[FoundCard] = []
    found = [card for level in DARK_LEVELS for card in _find(work < level, dpi, size)]
    apart = size.height / 2 * dpi / 25.4
    for card in sorted(found, key=lambda c: -c.support):
        if all(math.dist(_centre(card, size), _centre(other, size)) > apart for other in kept):
            kept.append(card)
    return sorted(kept, key=lambda c: _centre(c, size)[1])


def _centre(card: FoundCard, size: PageSize) -> tuple[float, float]:
    ((x, y),) = apply(card.homography, np.array([[size.width / 2, size.height / 2]]))
    return float(x), float(y)


def _find(fine: NDArray[np.bool_], dpi: float, size: PageSize) -> list[FoundCard]:
    # Dirt on a scanner's glass draws lines down the whole page, which would join everything.
    fine = fine & (fine.mean(axis=0) < STREAK_SHARE)
    dark = _any_in_block(fine, round(EDGE_DPI / BLOB_DPI))  # keeps thin, faint outlines
    dark &= _count_around(dark, 1) >= 3  # drops lone specks
    grown = _count_around(dark, max(1, round(JOIN_MM / 2 * BLOB_DPI / 25.4))) > 0
    px = BLOB_DPI / 25.4
    found = []
    for blob in _blobs(grown):
        marks = blob[dark[blob[:, 1], blob[:, 0]]].astype(np.float64)
        if len(marks) < 50:
            continue
        corners, width, height = _smallest_rectangle(marks)
        enlargement = math.sqrt(width * height / (size.width * size.height)) / px
        proportion = (width / max(height, 1.0)) / (size.width / size.height)
        if not (
            ENLARGEMENT[0] <= enlargement <= ENLARGEMENT[1]
            and abs(proportion - 1) <= PROPORTION_TOLERANCE
        ):
            continue
        scale = EDGE_DPI / BLOB_DPI
        rough = (corners + 0.5) * scale - 0.5
        sides = [
            _fit_side(
                fine,
                rough[i],
                rough[(i + 1) % 4],
                round(EDGE_SEARCH_MM * EDGE_DPI / 25.4),
                EDGE_TOLERANCE_MM * EDGE_DPI / 25.4,
            )
            for i in range(4)
        ]
        support = min(s for _, _, s in sides)
        exact = [_meet(*sides[i - 1][:2], *sides[i][:2]) for i in range(4)]
        to_page = dpi / EDGE_DPI
        target = [((x + 0.5) * to_page - 0.5, (y + 0.5) * to_page - 0.5) for x, y in exact]
        card = [(0.0, 0.0), (size.width, 0.0), (size.width, size.height), (0.0, size.height)]
        found.append(
            FoundCard(
                fit_transform(card, target),
                round(support, 3),
                round(enlargement, 3),
                support >= MIN_SUPPORT,
            )
        )
    return found
