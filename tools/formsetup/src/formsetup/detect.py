"""Finds the fillable places on a blank page from its printed lines.

1. Keep only long straight dark runs (box lines, rules, filled bars); text disappears.
2. White areas closed in by those lines are **cells**. Rows of equal narrow cells become character
   boxes, small squares become checkboxes, the rest text lines, photo or signature boxes.
3. Long thin rules, solid or dotted, with white space above them are write-on lines.

What the detector is unsure of (a cell with printed text in it, a rule across the page) is still
returned, with ``keep`` false and a reason, so the engineer switches it on instead of drawing it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Final

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from formsetup.pages import DPI, Gray

type Mask = NDArray[np.bool_]

WORK_DPI: Final = DPI // 2
PX: Final = WORK_DPI / 25.4
"""Working pixels per millimetre."""
LINE_GREY: Final = 215
"""Darker than this may be a printed line; many forms print boxes in light grey."""
TEXT_GREY: Final = 110
"""Darker than this inside a cell is printed text, not a light "please specify" hint."""
MIN_LINE_MM: Final = 2.4
RULE_MIN_MM: Final = 15.0
RULE_MAX_THICKNESS_MM: Final = 0.8
DOT_GAP_MM: Final = 1.2
RULE_ALONE: Final = 0.7
"""Share of a rule's dark pixels that must have white above and below."""
RECTANGULAR: Final = 0.93
"""Share of its bounding box a white area must fill to be a box."""
SPLIT_GAP: Final = 1.4
"""Widest blank gap inside one number, in boxes; a wider one separates two fields."""
PRINTED_SHARE: Final = 0.012
"""Share of dark pixels inside a cell from which it holds printed text."""


@dataclass(frozen=True, slots=True)
class Box:
    """Millimetres from the page's top-left corner."""

    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    def holds(self, other: Box) -> bool:
        return (
            self.x - 0.3 <= other.x
            and self.y - 0.3 <= other.y
            and self.right + 0.3 >= other.right
            and self.bottom + 0.3 >= other.bottom
        )


@dataclass(frozen=True, slots=True)
class Candidate:
    kind: str
    """char_boxes, text_line, checkbox, photo or signature."""
    region: Box
    boxes: tuple[Box, ...] = ()
    keep: bool = True
    note: str = ""
    room: float = 0.0
    """Written on a line: free height above it (a signature needs more than a line of text)."""


def _window_sum(mask: Mask, size: int) -> NDArray[np.int32]:
    padded = np.zeros((mask.shape[0], mask.shape[1] + 1), dtype=np.int32)
    np.cumsum(mask, axis=1, out=padded[:, 1:])
    result: NDArray[np.int32] = padded[:, size:] - padded[:, :-size]
    return result


def _dilate(mask: Mask, size: int) -> Mask:
    """True where any of the ``size`` pixels starting ``size - 1`` to the left is True."""
    wide = np.pad(mask, ((0, 0), (size - 1, size - 1)))
    grown: Mask = _window_sum(wide, size) > 0
    return grown


def long_runs(mask: Mask, size: int) -> Mask:
    """The pixels of horizontal runs of at least ``size``."""
    if mask.shape[1] < size:
        return np.zeros_like(mask)
    starts = _window_sum(mask, size) == size
    return _dilate(starts, size)


def _close_gaps(mask: Mask, size: int) -> Mask:
    """Joins horizontal runs separated by at most ``size`` pixels."""
    return mask | ~long_runs(~mask, size + 1)


def _runs(row: Mask) -> tuple[list[int], list[int]]:
    edges = np.flatnonzero(np.diff(np.concatenate(([False], row, [False])).astype(np.int8)))
    return edges[::2].tolist(), edges[1::2].tolist()


def areas(mask: Mask) -> list[tuple[int, int, int, int, int]]:
    """(left, top, right, bottom, pixels) of each 4-connected area; right and bottom exclusive."""
    parent: list[int] = []
    stats: list[list[int]] = []

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    above: list[tuple[int, int, int]] = []
    for y in range(mask.shape[0]):
        current: list[tuple[int, int, int]] = []
        first = 0
        for start, end in zip(*_runs(mask[y]), strict=True):
            label = len(parent)
            parent.append(label)
            stats.append([start, y, end, y + 1, end - start])
            while first < len(above) and above[first][1] <= start:
                first += 1
            i = first
            while i < len(above) and above[i][0] < end:
                a, b = root(above[i][2]), root(label)
                if a != b:
                    parent[b] = a
                    sa, sb = stats[a], stats[b]
                    stats[a] = [
                        min(sa[0], sb[0]),
                        min(sa[1], sb[1]),
                        max(sa[2], sb[2]),
                        max(sa[3], sb[3]),
                        sa[4] + sb[4],
                    ]
                i += 1
            current.append((start, end, label))
        above = current
    return [(s[0], s[1], s[2], s[3], s[4]) for i, s in enumerate(stats) if parent[i] == i]


def _shrink(image: Gray) -> Gray:
    """Half size, keeping the darkest of each 2x2 pixels so thin lines survive."""
    h, w = image.shape[0] // 2 * 2, image.shape[1] // 2 * 2
    small: Gray = image[:h, :w].reshape(h // 2, 2, w // 2, 2).min(axis=(1, 3))
    return small


def line_mask(small: Gray) -> Mask:
    dark = small < LINE_GREY
    size = round(MIN_LINE_MM * PX)
    across = long_runs(_close_gaps(dark, 1), size)
    down = long_runs(_close_gaps(dark.T, 1), size).T
    mask: Mask = across | down
    return mask


def _box(left: int, top: int, right: int, bottom: int) -> Box:
    return Box(
        round(left / PX, 2),
        round(top / PX, 2),
        round((right - left) / PX, 2),
        round((bottom - top) / PX, 2),
    )


def find_cells(small: Gray, lines: Mask) -> list[Box]:
    height, width = small.shape
    found = []
    for left, top, right, bottom, pixels in areas(~lines):
        if left == 0 or top == 0 or right == width or bottom == height:
            continue  # the paper around the form
        cell = _box(left, top, right, bottom)
        filled = pixels / ((right - left) * (bottom - top))
        if cell.width >= 2.0 and cell.height >= 2.0 and filled >= RECTANGULAR:
            found.append(cell)
    return found


def _pixels(small: Gray, box: Box, inset_mm: float = 0.0) -> Gray:
    x0, x1 = (round(v * PX) for v in (box.x + inset_mm, box.right - inset_mm))
    y0, y1 = (round(v * PX) for v in (box.y + inset_mm, box.bottom - inset_mm))
    part: Gray = small[max(0, y0) : max(0, y1), max(0, x0) : max(0, x1)]
    return part


def _share(small: Gray, box: Box, grey: int, inset_mm: float = 0.4) -> float:
    part = _pixels(small, box, inset_mm)
    return float((part < grey).mean()) if part.size else 0.0


def _same_row(a: Box, b: Box) -> bool:
    return abs(a.y - b.y) <= 0.5 and abs(a.bottom - b.bottom) <= 0.5


def _is_character(cell: Box) -> bool:
    return 2.2 <= cell.width <= 9.5 and 3.0 <= cell.height <= 13.0


def group_combs(small: Gray, cells: Sequence[Box]) -> tuple[list[Candidate], list[Box]]:
    """Runs of equal adjacent cells as character boxes, and the cells left over."""
    rows: list[list[Box]] = []
    for cell in sorted(cells, key=lambda c: (c.y, c.x)):
        row = next((r for r in rows if _same_row(r[0], cell)), None)
        if row is None:
            rows.append([cell])
        else:
            row.append(cell)
    combs: list[Candidate] = []
    rest: list[Box] = []
    for row in rows:
        runs: list[list[Box]] = []
        for cell in sorted(row, key=lambda c: c.x):
            last = runs[-1][-1] if runs else None
            if (
                last is not None
                and _is_character(cell)
                and _is_character(last)
                and abs(cell.width - last.width) <= 0.25 * last.width
                and cell.x - last.right <= 0.8
            ):
                runs[-1].append(cell)
            else:
                runs.append([cell])
        for joined in _bridge(small, runs):
            run = _without_printed_ends(small, joined)
            touching = all(b.x - a.right <= 0.8 for a, b in pairwise(run))
            if len(run) >= 3 or (len(run) == 2 and touching):
                region = _around(run)
                combs.append(Candidate("char_boxes", region, tuple(run)))
            else:
                rest.extend(run)
    return combs, rest


def _without_printed_ends(small: Gray, run: list[Box]) -> list[Box]:
    """A colon or short label in a table cell of the same size is not part of the boxes."""
    printed = [_share(small, b, TEXT_GREY) >= PRINTED_SHARE for b in run]
    if sum(printed) <= 2 and len(run) >= 5:
        while printed[0]:
            run, printed = run[1:], printed[1:]
        while printed[-1]:
            run, printed = run[:-1], printed[:-1]
    return run


def _bridge(small: Gray, runs: Sequence[list[Box]]) -> list[list[Box]]:
    """Joins neighbouring runs of equal boxes that are one field: parts of a number with a blank
    gap (``1234  567890``), or boxes hidden by a large pre-printed letter (the M of
    ``DD MM YYYY``), whose top line runs on."""
    joined: list[list[Box]] = []
    for run in runs:
        if joined and len(run) >= 2 and len(joined[-1]) >= 2:
            last = joined[-1][-1]
            pitch = run[1].x - run[0].x
            gap = run[0].x - last.right
            if gap > 0.8 and abs(run[0].width - last.width) <= 0.15 * last.width:
                missing = round(gap / pitch)
                top = Box(last.right, last.y - 0.5, gap, 0.5)
                line = float((_pixels(small, top) < LINE_GREY).any(axis=0).mean())
                if line > 0.95 and 1 <= missing <= 4 and abs(gap / pitch - missing) <= 0.12:
                    step = (run[0].x - last.x) / (missing + 1)
                    hidden = [
                        replace(last, x=round(last.x + step * i, 2)) for i in range(1, missing + 1)
                    ]
                    joined[-1] += [*hidden, *run]
                    continue
                between = Box(last.right, last.y, gap, last.height)
                if gap <= SPLIT_GAP * last.width and _share(small, between, LINE_GREY, 0.6) < 0.01:
                    joined[-1] += run
                    continue
        joined.append(list(run))
    return joined


def _around(boxes: Sequence[Box]) -> Box:
    x, y = min(b.x for b in boxes), min(b.y for b in boxes)
    right, bottom = max(b.right for b in boxes), max(b.bottom for b in boxes)
    return Box(x, y, round(right - x, 2), round(bottom - y, 2))


def classify(small: Gray, cell: Box) -> Candidate:
    w, h = cell.width, cell.height
    printed = _share(small, cell, TEXT_GREY) >= PRINTED_SHARE
    if w <= 8.0 and h <= 8.0 and abs(w - h) <= 0.3 * max(w, h):
        printed = printed or min(w, h) < 2.6  # the hole of a large letter
        note = "has printing inside, or part of a logo" if printed else ""
        return Candidate("checkbox", cell, keep=not printed, note=note)
    if 22 <= w <= 60 and 25 <= h <= 65 and 1.0 <= h / w <= 1.6:
        return Candidate("photo", cell)  # usually says "affix photograph" inside
    if printed:
        return Candidate("text_line", cell, keep=False, note="has printing inside")
    if w < 5.0 or h < 3.0:
        return Candidate("text_line", cell, keep=False, note="very small")
    if h >= 11.0:
        return Candidate("signature", cell, note="tall box: signature, or several text lines?")
    return Candidate("text_line", cell)


def _framed(small: Gray, rule: Box) -> bool:
    """A vertical line leaves an end of the rule, up or down: it is the edge of a frame."""
    for x in (rule.x, rule.right):
        for y in (rule.y - 2.6, rule.bottom + 0.2):
            part = _pixels(small, Box(x - 0.6, y, 1.2, 2.4)) < LINE_GREY
            if part.size and part.all(axis=0).any():
                return True
    return False


def _blank_beside(dark: Mask, near_mm: float, far_mm: float) -> Mask:
    """For each pixel: no dark pixel ``near`` to ``far`` millimetres above it (negative: below)."""
    if near_mm < 0:
        flipped: Mask = _blank_beside(dark[::-1], -near_mm, -far_mm)[::-1]
        return flipped
    near, far = round(near_mm * PX), round(far_mm * PX)
    height = dark.shape[0]
    sums = np.zeros((height + far + 1, dark.shape[1]), dtype=np.int32)
    np.cumsum(dark, axis=0, out=sums[far + 1 :])
    rows = np.arange(height) + far
    blank: Mask = sums[rows - near + 1] == sums[rows - far]
    return blank


def _regular(rule: Mask) -> bool:
    """Solid, or evenly spaced dots; the remains of small print are neither."""
    inked = rule.any(axis=0)
    if inked.mean() >= 0.7:
        return True
    pitches = np.diff(np.flatnonzero(np.diff(inked.astype(np.int8)) == 1))
    return pitches.size > 0 and bool(pitches.std() <= 0.25 * pitches.mean())


def _whole_line(dark: Mask, left: int, top: int, right: int, bottom: int) -> tuple[int, int]:
    """Extends a solid line over parts with printing close below, such as a signature's caption."""
    inked = dark[top:bottom].any(axis=0)
    while left > 0 and inked[left - 1]:
        left -= 1
    while right < len(inked) and inked[right]:
        right += 1
    return left, right


def find_rules(small: Gray, taken: Sequence[Box]) -> list[Candidate]:
    """Write-on lines, solid or dotted: long, thin, white above and below, and not the edge of a
    box. The white below also excludes the headline that joins the letters of a Bangla word."""
    dark = small < LINE_GREY
    alone = dark & _blank_beside(dark, 0.9, 3.4) & _blank_beside(dark, -0.9, -1.5)
    joined = long_runs(_close_gaps(alone, round(DOT_GAP_MM * PX)), round(RULE_MIN_MM * PX))
    page_mm = small.shape[1] / PX
    rules = []
    for left, top, right, bottom, _ in areas(joined):
        span = (slice(top, bottom), slice(left, right))
        if alone[span].sum() < RULE_ALONE * dark[span].sum() or not _regular(alone[span]):
            continue
        left, right = _whole_line(dark, left, top, right, bottom)
        if left == 0 or right == dark.shape[1]:
            continue  # a cutting line to the paper's edge
        rule = _box(left, top, right, bottom)
        edge = any(
            b.x - 1.0 < rule.right
            and rule.x < b.right + 1.0
            and b.y - 1.0 < rule.bottom
            and rule.y < b.bottom + 1.0
            for b in taken
        )
        if rule.height > RULE_MAX_THICKNESS_MM or edge or _framed(small, rule):
            continue
        room = 3.5
        for height in (5.0, 7.0, 10.0, 14.0):
            above = Box(rule.x, rule.y - height, rule.width, height - 0.6)
            if above.y < 0 or _share(small, above, LINE_GREY, 0.0) > 0.002:
                break
            room = height
        text = min(room, 7.0)
        region = Box(rule.x, round(rule.y - text, 2), rule.width, text)
        wide = rule.width > 0.85 * page_mm
        note = "a rule across the page: separator?" if wide else "written on a line"
        rules.append(Candidate("text_line", region, keep=not wide, note=note, room=room))
    return rules


def detect(image: Gray) -> list[Candidate]:
    """Fillable places on a 300-DPI page, top to bottom, left to right."""
    small = _shrink(image)
    cells = find_cells(small, line_mask(small))
    combs, rest = group_combs(small, cells)
    found = combs + [classify(small, cell) for cell in rest]
    # Printing inside most cells of a comb means a table of short texts, not character boxes.
    found = [_printed_comb(small, c) if c.boxes else c for c in found]
    found += _on_shading(small, found)
    found += find_rules(small, [c.region for c in found])
    return reading_order(found)


def _on_shading(small: Gray, found: Sequence[Candidate]) -> list[Candidate]:
    """Tick and character boxes printed on a grey panel, once the grey is removed."""
    block = round(4 * PX)
    h, w = small.shape[0] // block, small.shape[1] // block
    tiles = small[: h * block, : w * block].reshape(h, block, w, block)
    paper = np.percentile(tiles, 80, axis=(1, 3))
    shaded = (paper > 120) & (paper < LINE_GREY + 20)
    if not shaded.any():
        return []
    size = (small.shape[1], small.shape[0])
    smooth = Image.fromarray(paper.astype(np.uint8), "L").resize(size, Image.Resampling.BILINEAR)
    ground = np.maximum(np.asarray(smooth, dtype=np.float32), 120)
    flat = np.minimum(small / ground * 255, 255).astype(np.uint8)
    cells = find_cells(flat, line_mask(flat))
    combs, rest = group_combs(flat, cells)
    ticks = [c for c in (classify(flat, cell) for cell in rest) if c.kind == "checkbox" and c.keep]
    return [
        c
        for c in combs + ticks
        if not any(_touches(c.region, other.region) for other in found)
        and shaded[
            min(h - 1, int(c.region.y * PX) // block), min(w - 1, int(c.region.x * PX) // block)
        ]
    ]


def _touches(a: Box, b: Box) -> bool:
    return a.x < b.right and b.x < a.right and a.y < b.bottom and b.y < a.bottom


def _printed_comb(small: Gray, comb: Candidate) -> Candidate:
    printed = sum(_share(small, b, TEXT_GREY) >= PRINTED_SHARE for b in comb.boxes)
    if 2 * printed <= len(comb.boxes):
        return comb
    return replace(comb, note="has printing inside: a pre-printed value or DD MM YYYY?")


def reading_order(found: Sequence[Candidate]) -> list[Candidate]:
    rows: list[list[Candidate]] = []
    for item in sorted(found, key=lambda c: c.region.y + c.region.height / 2):
        middle = item.region.y + item.region.height / 2
        if rows:
            first = rows[-1][0].region
            if abs(first.y + first.height / 2 - middle) <= 2.0:
                rows[-1].append(item)
                continue
        rows.append([item])
    return [item for row in rows for item in sorted(row, key=lambda c: c.region.x)]


def corner_marks(image: Gray) -> dict[str, Box]:
    """Solid black squares near the page's corners, by corner (``tl``, ``tr``, ``bl``, ``br``)."""
    small = _shrink(image)
    height, width = small.shape
    reach = round(25 * PX)
    corners = {
        "tl": (0, 0),
        "tr": (width - reach, 0),
        "bl": (0, height - reach),
        "br": (width - reach, height - reach),
    }
    marks = {}
    for name, (x0, y0) in corners.items():
        window = small[y0 : y0 + reach, x0 : x0 + reach] < TEXT_GREY
        squares = []
        for left, top, right, bottom, pixels in areas(window):
            mark = _box(left + x0, top + y0, right + x0, bottom + y0)
            solid = pixels / ((right - left) * (bottom - top)) >= 0.95
            if solid and 2.5 <= mark.width <= 10 and abs(mark.width - mark.height) <= 0.4:
                squares.append(mark)
        if squares:  # a QR code nearby holds smaller squares
            marks[name] = max(squares, key=lambda b: b.width)
    return marks
