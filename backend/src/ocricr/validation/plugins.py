"""Normalizer and validator plugins named in Form Definitions (BUILD_PLAN §4.2 item 3; ADR 0030).

- **Normalizers** turn a keyed value into what is exported and compared: double keys agree when
  their normalized values are equal.
- **Validators** check a normalized value. In Phase 1 they only **warn**: the operator sees the
  warning and confirms the value as written on the form, which may itself be wrong (human decision
  2026-11-28). Hard rules from the bank wait for Phase 2.
- **Cross-field validators** check several final values of one document, also as warnings.

Every plugin has a parameter model; ``check_plugins`` refuses a Form Definition that names an
unknown plugin or gives it bad parameters, before it can be published.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ocricr.core.schemas.formdef import FieldDef, FormDefinition, PluginRef

type Value = str | bool | None


class _Params(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _NoParams(_Params):
    pass


class _Lengths(_Params):
    lengths: tuple[int, ...] = Field(min_length=1)


class _Range(_Params):
    min: int
    max: int

    @model_validator(mode="after")
    def _ordered(self) -> _Range:
        if self.min > self.max:
            raise ValueError("min must not exceed max")
        return self


class _Years(_Params):
    years: int = Field(ge=0, le=150)


# ---------------------------------------------------------------- normalizers


def _digits(text: str) -> str:
    """Every Unicode decimal digit (Bengali ones included) as an ASCII digit; nothing else."""
    return "".join(
        str(unicodedata.decimal(c)) for c in text if unicodedata.decimal(c, None) is not None
    )


NORMALIZERS: Final[Mapping[str, Callable[[str], str]]] = {
    "collapse_whitespace": lambda t: " ".join(t.split()),
    "uppercase": str.upper,
    "lowercase": str.lower,
    "strip_spaces": lambda t: "".join(t.split()),
    "digits_only": _digits,
}


def normalize(field: FieldDef, base: str | bool) -> str | bool:
    """The field's normalizers in order, on top of NFC (and ISO dates, done by keying)."""
    if isinstance(base, bool):
        return base
    text = unicodedata.normalize("NFC", base)
    for plugin in field.normalizers:
        text = NORMALIZERS[plugin.name](text)
    return text


# ---------------------------------------------------------------- validators


@dataclass(frozen=True, slots=True)
class Context:
    today: date


def _iso(value: Value) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


_EMAIL: Final = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@.]{2,}$")
_BD_MOBILE: Final = re.compile(r"^(?:880|0)1[3-9][0-9]{8}$")


def _valid_date(value: Value, p: Any, ctx: Context) -> bool:
    return _iso(value) is not None


def _not_in_future(value: Value, p: Any, ctx: Context) -> bool:
    day = _iso(value)
    return day is None or day <= ctx.today


def _nid(value: Value, p: Any, ctx: Context) -> bool:
    return (
        isinstance(value, str) and value.isascii() and value.isdigit() and len(value) in p.lengths
    )


def _mobile(value: Value, p: Any, ctx: Context) -> bool:
    return isinstance(value, str) and bool(_BD_MOBILE.fullmatch(value))


def _email(value: Value, p: Any, ctx: Context) -> bool:
    return isinstance(value, str) and bool(_EMAIL.fullmatch(value))


def _positive(value: Value, p: Any, ctx: Context) -> bool:
    return isinstance(value, str) and value.isdigit() and int(value) > 0


def _in_range(value: Value, p: Any, ctx: Context) -> bool:
    return isinstance(value, str) and value.isdigit() and p.min <= int(value) <= p.max


@dataclass(frozen=True, slots=True)
class FieldValidator:
    params: type[_Params]
    check: Callable[[Value, Any, Context], bool]


VALIDATORS: Final[Mapping[str, FieldValidator]] = {
    "valid_date": FieldValidator(_NoParams, _valid_date),
    "not_in_future": FieldValidator(_NoParams, _not_in_future),
    "nid_format": FieldValidator(_Lengths, _nid),
    "bd_mobile_format": FieldValidator(_NoParams, _mobile),
    "email_format": FieldValidator(_NoParams, _email),
    "positive_amount": FieldValidator(_NoParams, _positive),
    "integer_range": FieldValidator(_Range, _in_range),
}


def _params(plugin: PluginRef, model: type[_Params]) -> _Params:
    return model.model_validate(plugin.params)


def warnings(field: FieldDef, normalized: Value, ctx: Context) -> tuple[str, ...]:
    """Names of the field's validators that the value fails. Absent values are not checked."""
    if normalized is None:
        return ()
    failed = []
    for plugin in field.validators:
        validator = VALIDATORS[plugin.name]
        if not validator.check(normalized, _params(plugin, validator.params), ctx):
            failed.append(plugin.name)
    return tuple(failed)


# ---------------------------------------------------------------- cross-field


def _min_age(values: tuple[Value, ...], p: Any, ctx: Context) -> bool:
    born, at = (_iso(v) for v in values[:2])
    if born is None or at is None:
        return True
    years = at.year - born.year - ((at.month, at.day) < (born.month, born.day))
    return bool(years >= p.years)


def _differ(values: tuple[Value, ...], p: Any, ctx: Context) -> bool:
    present = [v for v in values if v not in (None, "")]
    return len(set(present)) == len(present)


def _nid_birth_year(values: tuple[Value, ...], p: Any, ctx: Context) -> bool:
    """A 17-digit NID number starts with the holder's year of birth."""
    number, born = values[0], _iso(values[1])
    if not isinstance(number, str) or len(number) != 17 or born is None:
        return True
    return number[:4] == f"{born.year:04d}"


def nid_forms(number: str, born: Value) -> tuple[str, ...]:
    """The ways one old NID number is written: 13 digits, or 17 with the year of birth in front."""
    if len(number) == 17:
        return number, number[4:]
    birth = _iso(born)
    if len(number) == 13 and birth is not None:
        return number, f"{birth.year:04d}{number}"
    return (number,)


@dataclass(frozen=True, slots=True)
class CrossFieldValidator:
    params: type[_Params]
    arity: int | None
    check: Callable[[tuple[Value, ...], Any, Context], bool]


CROSS_FIELD: Final[Mapping[str, CrossFieldValidator]] = {
    "min_age": CrossFieldValidator(_Years, 2, _min_age),
    "values_differ": CrossFieldValidator(_NoParams, None, _differ),
    "nid_birth_year": CrossFieldValidator(_NoParams, 2, _nid_birth_year),
}


def cross_field_warnings(
    definition: FormDefinition, normalized: Mapping[str, Value], ctx: Context
) -> tuple[str, ...]:
    """IDs of the form's cross-field rules that the document's normalized values fail."""
    failed = []
    for rule in definition.cross_field_rules:
        validator = CROSS_FIELD[rule.validator.name]
        values = tuple(normalized.get(name) for name in rule.fields)
        if not validator.check(values, _params(rule.validator, validator.params), ctx):
            failed.append(rule.id)
    return tuple(failed)


# ---------------------------------------------------------------- checking a form


def check_plugins(definition: FormDefinition) -> list[str]:
    """Problems with the plugins a Form Definition names; empty if it can be used."""
    problems: list[str] = []

    def check(where: str, plugin: PluginRef, model: type[_Params] | None) -> None:
        if model is None:
            problems.append(f"{where}: unknown plugin {plugin.name!r}")
            return
        try:
            _params(plugin, model)
        except ValidationError:
            problems.append(f"{where}: invalid parameters for {plugin.name!r}")

    for field in definition.fields:
        for plugin in field.normalizers:
            known = plugin.name in NORMALIZERS
            check(f"{field.name}.normalizers", plugin, _NoParams if known else None)
        for plugin in field.validators:
            validator = VALIDATORS.get(plugin.name)
            check(f"{field.name}.validators", plugin, validator.params if validator else None)
    for rule in definition.cross_field_rules:
        cross = CROSS_FIELD.get(rule.validator.name)
        check(f"cross_field_rules.{rule.id}", rule.validator, cross.params if cross else None)
        if cross is not None and cross.arity is not None and len(rule.fields) != cross.arity:
            problems.append(f"cross_field_rules.{rule.id}: needs {cross.arity} fields")
    return problems
