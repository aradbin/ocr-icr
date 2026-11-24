"""Real-world form problems (BUILD_PLAN §4.4), injected at configurable rates.

The ground truth always records what a careful human reader would accept as the value, e.g. the
corrected character after an overwrite, or "not ticked" for a scribbled-out tick. Every injected
problem is listed in the item's ``meta.json``, so evaluation can report results per edge case.
"""

from __future__ import annotations

import string
from dataclasses import dataclass, field

import numpy as np

from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
    Charset,
    CheckboxSpec,
    DateSpec,
    FieldDef,
    RadioGroupSpec,
    TextLineSpec,
)
from synthgen.config import EdgeCaseRates
from synthgen.values import Value, is_presence

# Common Bangla name parts and place names (not any real person's name).
_BN_GIVEN = ("রহিম", "করিম", "ফাতেমা", "আয়েশা", "নুসরাত", "তানভীর", "সালমা", "জামাল", "রোকেয়া")
_BN_FAMILY = ("হোসেন", "ইসলাম", "রহমান", "আক্তার", "বেগম", "চৌধুরী", "উদ্দিন", "খান", "সরকার")
_BN_PLACES = ("ঢাকা", "মিরপুর", "চট্টগ্রাম", "খুলনা", "সিলেট", "গুলশান", "ধানমন্ডি", "রংপুর")

CHECKBOX = "__checkbox__"


@dataclass(slots=True)
class FieldPlan:
    value: Value
    tags: list[str] = field(default_factory=list)
    decoy: str | None = None
    """Text lines: a wrong word written first and crossed out."""
    box_fix: tuple[int, str, str] | None = None
    """Boxed fields: (box index, wrong character, 'overwrite' | 'strike')."""
    outside: bool = False
    scribbled: str | None = None
    """Radio option value (or CHECKBOX) whose tick is scribbled out."""


def _pick(rng: np.random.Generator, items: tuple[str, ...] | list[str]) -> str:
    return items[int(rng.integers(len(items)))]


def _wrong_char(right: str, charset: Charset | None, rng: np.random.Generator) -> str:
    pool = string.digits if right.isdigit() or charset is Charset.DIGITS else string.ascii_uppercase
    return _pick(rng, [c for c in pool if c != right])


def _misspell(word: str, rng: np.random.Generator) -> str:
    if len(word) < 2:
        return word + _pick(rng, list(string.ascii_lowercase))
    i = int(rng.integers(len(word)))
    letters = [c for c in string.ascii_lowercase if c != word[i].lower()]
    replacement = _pick(rng, letters)
    return word[:i] + (replacement.upper() if word[i].isupper() else replacement) + word[i + 1 :]


def bangla_text(rng: np.random.Generator, places: bool) -> str:
    if places:
        return f"{_pick(rng, _BN_PLACES)}, {_pick(rng, _BN_PLACES)}"
    return f"{_pick(rng, _BN_GIVEN)} {_pick(rng, _BN_FAMILY)}"


def plan_field(
    f: FieldDef, value: Value, rates: EdgeCaseRates, rng: np.random.Generator
) -> FieldPlan:
    plan = FieldPlan(value)
    if is_presence(f):
        return plan
    if f.required and not value.is_empty and rng.random() < rates.missing_required:
        return FieldPlan(Value(None, None), ["missing_required"])
    if value.is_empty:
        return plan
    spec, written = f.spec, value.written
    if isinstance(spec, CheckboxSpec):
        if rng.random() < rates.scribbled_checkbox:
            return FieldPlan(Value(False, False), ["scribbled_checkbox"], scribbled=CHECKBOX)
        return plan
    if isinstance(spec, RadioGroupSpec):
        if rng.random() < rates.scribbled_checkbox:
            others = [o.value for o in spec.options if o.value != written]
            plan.scribbled = _pick(rng, others)
            plan.tags.append("scribbled_checkbox")
        return plan
    if not isinstance(written, str):
        return plan
    if isinstance(spec, TextLineSpec):
        if (
            f.charset is Charset.LATIN_TEXT
            and "@" not in written
            and rng.random() < rates.bangla_text
        ):
            text = bangla_text(rng, places="address" in f.name)
            return FieldPlan(Value(text, text), ["bangla_text"])
        if rng.random() < rates.strike_through:
            plan.decoy = _misspell(written.split()[0], rng)
            plan.tags.append("strike_through")
    elif isinstance(spec, CharBoxesSpec | DateSpec):
        positions = [i for i, c in enumerate(written) if c != " "]
        roll = rng.random()
        if positions and roll < rates.overwrite + rates.strike_through:
            i = int(positions[int(rng.integers(len(positions)))])
            mode = "overwrite" if roll < rates.overwrite else "strike"
            plan.box_fix = (i, _wrong_char(written[i], f.charset, rng), mode)
            plan.tags.append("overwrite" if mode == "overwrite" else "strike_through")
    if rng.random() < rates.outside_box:
        plan.outside = True
        plan.tags.append("outside_box")
    return plan
