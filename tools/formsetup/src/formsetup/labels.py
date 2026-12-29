"""Reads the printed labels of a blank form and gives each fillable place its label.

``LabelReader`` is the interface; ``TesseractReader`` runs the locally installed Tesseract
(Apache-2.0, a development tool, ADR 0017) on our own rendering of the page. Without it the draft
simply has no labels. Only Latin letters are read: words in other scripts are dropped, not guessed.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

import numpy as np
from PIL import Image

from formsetup.detect import LINE_GREY, Box, Candidate, long_runs
from formsetup.pages import DPI, Gray

MIN_CONFIDENCE: Final = 75.0
MIN_SHORT_CONFIDENCE: Final = 20.0
"""Tesseract is unsure of two-letter words standing alone, and they are the common answers."""
_ASCII: Final = str.maketrans(
    {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-"}
)
WORD_GAP_MM: Final = 3.5
SIDE_REACH_MM: Final = 40.0
"""A label may start this far from its box, e.g. in a two-column layout."""
QUESTION_REACH_MM: Final = 60.0
MAX_LABEL: Final = 80
SNIPPET_MARGIN: Final = 30
"""White pixels around a snippet; Tesseract misses text that touches the edge."""


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    box: Box


class LabelReader(Protocol):
    def words(self, image: Gray) -> list[Word]:
        """Printed words of a 300-DPI page."""
        ...

    def snippet(self, image: Gray, area: Box) -> list[Word]:
        """A closer look at one small area: short words the page-wide pass skips."""
        ...


class NoReader:
    def words(self, image: Gray) -> list[Word]:
        return []

    def snippet(self, image: Gray, area: Box) -> list[Word]:
        return []


def _without_lines(image: Gray) -> Gray:
    """Box lines painted white: they confuse word finding. Only runs far longer than any stroke
    of a letter, so the words themselves are untouched."""
    dark = image < LINE_GREY
    across = long_runs(dark, round(8.0 * DPI / 25.4))
    down = long_runs(dark.T, round(4.0 * DPI / 25.4)).T
    result: Gray = np.where(across | down, np.uint8(255), image)
    return result


class TesseractReader:
    def __init__(self) -> None:
        self._exe = shutil.which("tesseract")

    @property
    def available(self) -> bool:
        return self._exe is not None

    def words(self, image: Gray) -> list[Word]:
        return self._read(_without_lines(image), "11")

    def snippet(self, image: Gray, area: Box) -> list[Word]:
        x0, y0, x1, y1 = (
            max(0, round(v * DPI / 25.4)) for v in (area.x, area.y, area.right, area.bottom)
        )
        crop = _without_lines(image)[y0:y1, x0:x1]
        if min(crop.shape) < 10:
            return []
        framed = np.pad(crop, SNIPPET_MARGIN, constant_values=255)
        mm = 25.4 / DPI
        dx, dy = (x0 - SNIPPET_MARGIN) * mm, (y0 - SNIPPET_MARGIN) * mm
        return [
            Word(w.text, Box(w.box.x + dx, w.box.y + dy, w.box.width, w.box.height))
            for w in self._read(framed, "6")
        ]

    def _read(self, image: Gray, layout: str) -> list[Word]:
        if self._exe is None:
            return []
        png = io.BytesIO()
        Image.fromarray(image, "L").save(png, format="PNG", dpi=(DPI, DPI))
        out = subprocess.run(  # noqa: S603 - fixed arguments, our own PNG on stdin
            [self._exe, "stdin", "stdout", "--psm", layout, "-l", "eng", "tsv"],
            input=png.getvalue(),
            capture_output=True,
            check=True,
            timeout=120,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
        return parse_tsv(out.stdout.decode("utf-8", "replace"))


def parse_tsv(text: str) -> list[Word]:
    words = []
    mm = 25.4 / DPI
    for row in text.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) != 12:
            continue
        word = cols[11].strip().translate(_ASCII)
        needed = MIN_SHORT_CONFIDENCE if word.lower() in {"yes", "no"} else MIN_CONFIDENCE
        if not word or not word.isascii() or float(cols[10]) < needed:
            continue
        x, y, w, h = (int(v) * mm for v in cols[6:10])
        if h <= 8.0:
            words.append(Word(word, Box(x, y, w, h)))
    return words


def _lines(words: Sequence[Word]) -> list[list[Word]]:
    rows: list[list[Word]] = []
    for word in sorted(words, key=lambda w: w.box.y + w.box.height / 2):
        middle = word.box.y + word.box.height / 2
        if rows:
            last = rows[-1][-1].box
            if abs(last.y + last.height / 2 - middle) <= 1.5:
                rows[-1].append(word)
                continue
        rows.append([word])
    return [sorted(row, key=lambda w: w.box.x) for row in rows]


_EDGES: Final = " .:;,|/\\_-=+@*'\"[]{}<>~`"


def clean(words: Sequence[str]) -> str:
    """One label: item numbers, leader dots and stray marks removed."""
    text = " ".join(words)
    text = re.sub(r"[._]{2,}", " ", text)
    text = re.sub(r"\s+", " ", text).strip(_EDGES)
    text = re.sub(r"^(?:\(?[0-9]{1,2}[.)]|[a-z][.)])\s*", "", text)
    text = text.strip(_EDGES)
    if text.count("(") != text.count(")"):
        text = text.strip("() ")
    letters = sum(c.isalpha() for c in text)
    return text[:MAX_LABEL].strip() if letters >= 2 else ""


def _joined(row: Sequence[Word]) -> list[Word]:
    """The words of ``row``, walking away from its first word, up to the first wide gap."""
    kept = [row[0]]
    for word in row[1:]:
        a, b = sorted((kept[-1].box, word.box), key=lambda box: box.x)
        if b.x - a.right > WORD_GAP_MM:
            break
        kept.append(word)
    return kept


def _text(rows: Sequence[Sequence[Word]]) -> str:
    return clean([w.text for row in rows for w in sorted(row, key=lambda w: w.box.x)])


def _beside(
    region: Box,
    words: Sequence[Word],
    others: Sequence[Box],
    right: bool,
    reach: float = SIDE_REACH_MM,
) -> str:
    def in_band(box: Box) -> bool:
        return region.y - 1.5 <= box.y + box.height / 2 <= region.bottom + 1.5

    walls = [b for b in others if b.y < region.bottom and b.bottom > region.y]
    if right:
        limit = min([b.x for b in walls if b.x >= region.right - 0.5] + [region.right + 80])
        near = [w for w in words if in_band(w.box) and region.right - 1 <= w.box.x < limit]
    else:
        limit = max([b.right for b in walls if b.right <= region.x + 0.5] + [0.0])
        near = [
            w for w in words if in_band(w.box) and w.box.right <= region.x + 1 and w.box.x >= limit
        ]
    rows = []
    for row in _lines(near):
        ordered = row if right else row[::-1]
        first = ordered[0].box
        distance = first.x - region.right if right else region.x - first.right
        if distance <= (6.0 if right else reach):
            rows.append(_joined(ordered))
    return _text(rows)


def _above(region: Box, words: Sequence[Word], others: Sequence[Box]) -> str:
    limit = max(
        [b.bottom for b in others if b.bottom <= region.y + 0.5 and _overlap(b, region)] + [0.0]
    )
    near = [
        w
        for w in words
        if max(limit, region.y - 6.0) - 0.5 <= w.box.y
        and w.box.bottom <= region.y + 0.7
        and region.x - 2 <= w.box.x < region.right
    ]
    rows = _lines(near)
    return _text([_joined(rows[-1])]) if rows else ""


def _below(region: Box, words: Sequence[Word]) -> str:
    """Under a signature line. One line of text, or two when both belong to the line."""
    near = [
        w
        for w in words
        if region.bottom <= w.box.y + w.box.height / 2 <= region.bottom + 8.0
        and region.x - 3 <= w.box.x
        and w.box.right <= region.right + 3
    ]
    return _text(_lines(near)[:2])


def _overlap(a: Box, b: Box) -> bool:
    return a.x < b.right and b.x < a.right


def _inside(region: Box, words: Sequence[Word]) -> str:
    return _text(_lines([w for w in words if region.holds(w.box)]))


def label_for(item: Candidate, words: Sequence[Word], others: Sequence[Box]) -> str:
    """The printed label of ``item``; ``others`` are the other fillable places on the page."""
    region = item.region
    after: Callable[[], str] = lambda: _beside(region, words, others, right=True)  # noqa: E731
    before: Callable[[], str] = lambda: _beside(region, words, others, right=False)  # noqa: E731
    above: Callable[[], str] = lambda: _above(region, words, others)  # noqa: E731
    inside: Callable[[], str] = lambda: _inside(region, words)  # noqa: E731
    if item.room:
        beside = _beside(region, words, others, right=False, reach=3.5)
        under = _below(region, words)
        if re.search(r"signat|seal", under, re.IGNORECASE):
            return under
        return beside or under or above()
    in_a_row = any(
        b.width <= 8 and abs(b.y - region.y) <= 2 and 0 < region.x - b.x <= 50 for b in others
    )
    order = {
        # In a row of options, the words on the left belong to the option before.
        "checkbox": (after,) if in_a_row else (after, before),
        "char_boxes": (before, above),
        "photo": (inside, above, before),
        "signature": (above, before, inside),
    }.get(item.kind, (before, above, inside))
    return next((text for find in order if (text := find())), "")


def heading_left_of(region: Box, words: Sequence[Word], others: Sequence[Box]) -> str:
    """The question a row of options answers: beside the first option, or above it."""
    return _beside(region, words, others, right=False, reach=QUESTION_REACH_MM) or _above(
        Box(max(0, region.x - 3), region.y, 60, region.height), words, others
    )


def _covers(known: Box, box: Box) -> bool:
    x, y = box.x + box.width / 2, box.y + box.height / 2
    return known.x <= x <= known.right and known.y <= y <= known.bottom


def read_page(image: Gray, found: Sequence[Candidate], reader: LabelReader) -> list[Word]:
    """The page's words, with a closer look where a place got no label: beside a tick box, and
    inside a text box, which may hold a light hint ("In words")."""
    words = reader.words(image)
    kept = [c.region for c in found if c.keep]
    more: list[Word] = []
    for item in found:
        others = [r for r in kept if r is not item.region]
        if not item.keep or item.room or label_for(item, words, others):
            continue
        box = item.region
        if item.kind == "text_line":
            more += reader.snippet(image, box)
        if item.kind != "checkbox":
            continue
        walls = [
            b.x
            for b in (c.region for c in found)
            if b.y < box.bottom and b.bottom > box.y and b.x > box.right
        ]
        end = min([box.right + 30, image.shape[1] * 25.4 / DPI, *walls])
        if end - box.right > 2:
            area = Box(box.right + 0.4, box.y - 1.0, end - box.right - 0.6, box.height + 2.0)
            more += [
                word
                for word in reader.snippet(image, area)
                if not any(_covers(known.box, word.box) for known in words)
            ]
    return words + more
