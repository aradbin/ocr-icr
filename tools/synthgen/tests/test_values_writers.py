import re
from datetime import date
from typing import Any

import numpy as np
import pytest

from ocricr.core.schemas.formdef import FieldDef
from synthgen.config import load_config
from synthgen.fonts import REPO_ROOT
from synthgen.template import load_bundle
from synthgen.values import (
    GENERATORS,
    Context,
    GenerationError,
    Value,
    default_generator,
    fits,
)
from synthgen.writers import assign_splits, make_writer

DEMO = REPO_ROOT / "forms" / "demo-aof"
BUNDLE = load_bundle(DEMO)
REF = date(2026, 1, 15)


def run(name: str, field: str, params: dict[str, Any] | None = None, seed: int = 0,
        values: dict[str, Value] | None = None) -> Value:  # fmt: skip
    ctx = Context(
        np.random.default_rng(seed), BUNDLE.form.field(field), REF, params or {}, values or {}
    )
    return GENERATORS[name](ctx)


@pytest.mark.parametrize("seed", range(20))
def test_generators_produce_plausible_values(seed: int) -> None:
    name = run("person_name", "applicant_name", seed=seed)
    assert isinstance(name.written, str)
    assert name.normalized == name.written.upper()
    assert name.attributes["gender"] in {"male", "female"}
    nid = run("digits", "nid_number", {"lengths": [10, 13, 17]}, seed)
    assert isinstance(nid.written, str)
    assert len(nid.written) in {10, 13, 17}
    assert nid.written[0] != "0"
    mobile = run("mobile_bd", "mobile_number", seed=seed)
    assert re.fullmatch(r"01[3-9]\d{8}", str(mobile.written))
    deposit = run("amount", "initial_deposit", {"min": 500, "max": 2000000, "round_to": 100}, seed)
    assert 500 <= int(str(deposit.written)) <= 2000000
    assert int(str(deposit.written)) % 100 == 0
    mail = run("email", "email", seed=seed)
    assert str(mail.written).rsplit("@", 1)[1] in {"example.com", "example.org", "mail.example.net"}


@pytest.mark.parametrize("seed", range(20))
def test_dates_respect_age_limits(seed: int) -> None:
    dob = run("date", "date_of_birth", {"min_age_years": 18, "max_age_years": 85}, seed)
    born = date.fromisoformat(str(dob.normalized))
    assert date(1940, 1, 1) < born <= date(2008, 1, 15)
    assert dob.written == born.strftime("%d%m%Y")
    recent = run("date", "application_date", {"min_days_ago": 0, "max_days_ago": 60}, seed)
    assert 0 <= (REF - date.fromisoformat(str(recent.normalized))).days <= 60


def test_linked_generators() -> None:
    applicant = Value("RINA DAS", "RINA DAS", {"gender": "female"})
    values = {"applicant_name": applicant}
    gender = run("attribute_of", "gender", {"field": "applicant_name", "attribute": "gender"},
                 values=values)  # fmt: skip
    assert gender.written == "female"
    spouse = run("person_name", "spouse_name", {"opposite_gender_of": "applicant_name"},
                 values=values)  # fmt: skip
    assert spouse.attributes["gender"] == "male"
    assert (
        run("same_as", "declaration_date", {"field": "applicant_name"}, values=values) == applicant
    )
    with pytest.raises(GenerationError):
        run("same_as", "declaration_date", {"field": "missing"})
    with pytest.raises(GenerationError):
        run(
            "attribute_of", "gender", {"field": "applicant_name", "attribute": "age"}, values=values
        )


def test_defaults_by_field_type() -> None:
    form = BUNDLE.form
    assert default_generator(form.field("kyc_verified")) == "checkbox"
    assert default_generator(form.field("account_type")) == "radio"
    assert default_generator(form.field("declaration_date")) == "date"
    assert default_generator(form.field("account_number")) == "digits"
    assert default_generator(form.field("occupation")) == "words"
    with pytest.raises(GenerationError):
        default_generator(form.field("applicant_photo"))


def test_fits_respects_capacity() -> None:
    share: FieldDef = BUNDLE.form.field("nominee_share_percent")
    assert fits(share, Value("100", "100"))
    assert not fits(share, Value("1000", "1000"))
    assert fits(BUNDLE.form.field("kyc_verified"), Value(True, True))


def test_config_covers_only_real_fields() -> None:
    config = load_config(DEMO / "synth.yaml")
    names = {f.name for f in BUNDLE.form.fields}
    assert set(config.fields) <= names
    assert {s.generator for s in config.fields.values()} <= set(GENERATORS)


def test_writers_are_deterministic_and_varied() -> None:
    assert make_writer(3, 42) == make_writer(3, 42)
    writers = [make_writer(i, 42) for i in range(9)]
    assert len({w.font for w in writers}) == 9
    assert make_writer(3, 42) != make_writer(3, 43)


def test_split_assignment() -> None:
    assert assign_splits(4) == ["train", "dev", "calibration", "test"]
    splits = assign_splits(20)
    assert splits.count("train") == 14
    assert splits.count("test") == 2
    with pytest.raises(ValueError, match="at least 4"):
        assign_splits(3)
