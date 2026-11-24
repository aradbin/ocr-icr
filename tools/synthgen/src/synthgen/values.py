"""Generic value generators. Every value is fictional: names are random combinations of common
name parts, numbers are random digits. Nothing is copied from real people or documents.

A generator returns a ``Value``: what the writer puts on paper (``written``) and the canonical value
that a perfect pipeline should export (``normalized``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import numpy as np

from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
    CheckboxSpec,
    DateSpec,
    FieldDef,
    PresenceSpec,
    RadioGroupSpec,
    TextLineSpec,
)

_MALE = [
    "Abdul",
    "Rahim",
    "Karim",
    "Tanvir",
    "Sabbir",
    "Mahmud",
    "Arif",
    "Rafiq",
    "Jamal",
    "Kamal",
    "Hasan",
    "Imran",
    "Faruk",
    "Sohel",
    "Nayeem",
    "Rakib",
    "Shakil",
    "Zahid",
    "Monir",
    "Anis",
    "Biplob",
    "Dipu",
    "Sujon",
    "Ratan",
    "Prodip",
    "Amit",
    "Shuvo",
    "Rony",
]
_FEMALE = [
    "Fatema",
    "Ayesha",
    "Nusrat",
    "Shirin",
    "Rokeya",
    "Salma",
    "Taslima",
    "Farzana",
    "Sharmin",
    "Nasrin",
    "Rumana",
    "Jannat",
    "Mitu",
    "Sumaiya",
    "Tania",
    "Lipi",
    "Dipa",
    "Rina",
    "Shapla",
    "Moushumi",
    "Nadia",
    "Sadia",
    "Puja",
    "Anika",
]
_PREFIX_MALE = ("Md", "Mohammad", "Sheikh", "")
_PREFIX_FEMALE = ("Mst", "Most", "")
_FAMILY = [
    "Ahmed",
    "Hossain",
    "Islam",
    "Rahman",
    "Chowdhury",
    "Khan",
    "Akter",
    "Begum",
    "Sarkar",
    "Das",
    "Roy",
    "Saha",
    "Barua",
    "Mia",
    "Talukder",
    "Mondal",
    "Uddin",
    "Haque",
    "Alam",
    "Biswas",
    "Paul",
    "Sheikh",
    "Bhuiyan",
    "Karim",
]
_AREAS = [
    "Banani",
    "Mohakhali",
    "Kalabagan",
    "Shyamoli",
    "Lalbagh",
    "Badda",
    "Rampura",
    "Tejgaon",
    "Kazipara",
    "Pallabi",
    "Khulshi",
    "Nasirabad",
    "Halishahar",
    "Sonadanga",
    "Ambarkhana",
]
_CITIES = [
    "Dhaka",
    "Chattogram",
    "Khulna",
    "Sylhet",
    "Rajshahi",
    "Barishal",
    "Rangpur",
    "Mymensingh",
    "Cumilla",
    "Gazipur",
    "Bogura",
    "Jashore",
]
_EMAIL_DOMAINS = ("example.com", "example.org", "mail.example.net")
"""Reserved example domains (RFC 2606): never a real mailbox."""


@dataclass(frozen=True, slots=True)
class Value:
    written: str | bool | None
    normalized: str | bool | None
    attributes: Mapping[str, str] = field(default_factory=dict)
    """Facts other fields can depend on, e.g. the gender behind a generated name."""

    @property
    def is_empty(self) -> bool:
        return self.written is None or self.written == ""


class GenerationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Context:
    rng: np.random.Generator
    field: FieldDef
    reference_date: date
    params: Mapping[str, Any]
    values: Mapping[str, Value]
    """Values generated so far for this document (for ``same_as``)."""


def _pick[T](rng: np.random.Generator, items: tuple[T, ...] | list[T]) -> T:
    return items[int(rng.integers(len(items)))]


def _collapse(text: str) -> str:
    return " ".join(text.split())


def person_name(ctx: Context) -> Value:
    rng = ctx.rng
    gender = ctx.params.get("gender") or _pick(rng, ("male", "female"))
    if "opposite_gender_of" in ctx.params:
        other = ctx.values.get(str(ctx.params["opposite_gender_of"]))
        if other is not None and other.attributes.get("gender") in {"male", "female"}:
            gender = "female" if other.attributes["gender"] == "male" else "male"
    given = _pick(rng, _MALE if gender == "male" else _FEMALE)
    prefix = _pick(rng, _PREFIX_MALE if gender == "male" else _PREFIX_FEMALE)
    parts = [prefix, given]
    if rng.random() < 0.5:
        parts.append(_pick(rng, _MALE if gender == "male" else _FEMALE))
    parts.append(_pick(rng, _FAMILY))
    name = _collapse(" ".join(parts))
    return Value(name, name.upper(), {"gender": gender})


def choice(ctx: Context) -> Value:
    value = str(_pick(ctx.rng, list(ctx.params["values"])))
    return Value(value, _collapse(value).upper())


def digits(ctx: Context) -> Value:
    length = int(_pick(ctx.rng, list(ctx.params.get("lengths", [_capacity(ctx.field) or 10]))))
    first = str(int(ctx.rng.integers(1, 10)))
    rest = "".join(str(int(d)) for d in ctx.rng.integers(0, 10, size=length - 1))
    return Value(first + rest, first + rest)


def mobile_bd(ctx: Context) -> Value:
    operator = _pick(ctx.rng, ("3", "4", "5", "6", "7", "8", "9"))
    number = "01" + operator + "".join(str(int(d)) for d in ctx.rng.integers(0, 10, size=8))
    return Value(number, number)


def amount(ctx: Context) -> Value:
    low, high = int(ctx.params["min"]), int(ctx.params["max"])
    step = int(ctx.params.get("round_to", 1))
    # Log-uniform: small amounts are more common than large ones.
    raw = float(np.exp(ctx.rng.uniform(np.log(low), np.log(high))))
    value = str(max(low, round(raw / step) * step))
    return Value(value, value)


def email(ctx: Context) -> Value:
    given = _pick(ctx.rng, _MALE + _FEMALE).lower()
    family = _pick(ctx.rng, _FAMILY).lower()
    number = int(ctx.rng.integers(1, 999))
    sep = _pick(ctx.rng, (".", "_", ""))
    address = f"{given}{sep}{family}{number}@{_pick(ctx.rng, _EMAIL_DOMAINS)}"
    return Value(address, address)


def address(ctx: Context) -> Value:
    rng = ctx.rng
    text = (
        f"House {int(rng.integers(1, 120))}, Road {int(rng.integers(1, 40))}, "
        f"{_pick(rng, _AREAS)}, {_pick(rng, _CITIES)}"
    )
    return Value(text, text.upper())


def random_date(ctx: Context) -> Value:
    ref, p = ctx.reference_date, ctx.params
    if "min_age_years" in p:
        newest = ref - timedelta(days=round(365.25 * float(p["min_age_years"])))
        oldest = ref - timedelta(days=round(365.25 * float(p["max_age_years"])))
    else:
        newest = ref - timedelta(days=int(p.get("min_days_ago", 0)))
        oldest = ref - timedelta(days=int(p.get("max_days_ago", 365)))
    day = oldest + timedelta(days=int(ctx.rng.integers(0, (newest - oldest).days + 1)))
    return Value(day.strftime("%d%m%Y"), day.isoformat())


def same_as(ctx: Context) -> Value:
    source = ctx.values.get(str(ctx.params["field"]))
    if source is None:
        raise GenerationError("same_as refers to a field generated later or not at all")
    return source


def attribute_of(ctx: Context) -> Value:
    """Copy an attribute of another field's value, e.g. the gender behind the applicant's name.

    ``override_value`` replaces it at ``override_rate`` (e.g. a small share of 'third_gender').
    """
    source = ctx.values.get(str(ctx.params["field"]))
    if source is None:
        raise GenerationError("attribute_of refers to a field generated later or not at all")
    value = source.attributes.get(str(ctx.params["attribute"]))
    if value is None:
        raise GenerationError("source value has no such attribute")
    if "override_value" in ctx.params and ctx.rng.random() < float(ctx.params["override_rate"]):
        value = str(ctx.params["override_value"])
    return Value(value, value)


def checkbox(ctx: Context) -> Value:
    ticked = bool(ctx.rng.random() < float(ctx.params.get("tick_rate", 0.5)))
    return Value(ticked, ticked)


def radio(ctx: Context) -> Value:
    spec = ctx.field.spec
    if not isinstance(spec, RadioGroupSpec):
        raise GenerationError("radio generator needs a radio_group field")
    option = _pick(ctx.rng, spec.options).value
    return Value(option, option)


def words(ctx: Context) -> Value:
    count = int(ctx.rng.integers(1, 4))
    text = " ".join(_pick(ctx.rng, _AREAS) for _ in range(count))
    return Value(text, text.upper())


GENERATORS: dict[str, Callable[[Context], Value]] = {
    "person_name": person_name,
    "choice": choice,
    "digits": digits,
    "mobile_bd": mobile_bd,
    "amount": amount,
    "email": email,
    "address": address,
    "date": random_date,
    "same_as": same_as,
    "attribute_of": attribute_of,
    "checkbox": checkbox,
    "radio": radio,
    "words": words,
}


def default_generator(field: FieldDef) -> str:
    spec = field.spec
    if isinstance(spec, CheckboxSpec):
        return "checkbox"
    if isinstance(spec, RadioGroupSpec):
        return "radio"
    if isinstance(spec, DateSpec):
        return "date"
    if isinstance(spec, CharBoxesSpec):
        return "digits" if field.charset and field.charset.value == "digits" else "words"
    if isinstance(spec, TextLineSpec):
        return "words"
    raise GenerationError(f"no default generator for {field.type}")  # presence fields are separate


def _capacity(field: FieldDef) -> int | None:
    spec = field.spec
    if isinstance(spec, CharBoxesSpec):
        return spec.count
    if isinstance(spec, DateSpec):
        return spec.box_count
    if isinstance(spec, TextLineSpec):
        return spec.max_length
    return None


def fits(field: FieldDef, value: Value) -> bool:
    """Whether the written value fits the field (box count, maximum length)."""
    capacity = _capacity(field)
    return not isinstance(value.written, str) or capacity is None or len(value.written) <= capacity


def is_presence(field: FieldDef) -> bool:
    return isinstance(field.spec, PresenceSpec)
