"""Roles, permissions and masking (Phase 1 plan §5.11; ADR 0027)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ocricr.core.masking import MASK_CHAR, clusters, is_masked, mask
from ocricr.core.permissions import (
    CONTENT_PERMISSIONS,
    MACHINE_PERMISSIONS,
    NO_CONTENT_ROLES,
    ROLE_PERMISSIONS,
    Permission,
    Role,
    permissions_for,
)
from ocricr.core.schemas.formdef import PiiClass


def test_every_role_has_permissions_and_every_permission_a_role() -> None:
    assert set(ROLE_PERMISSIONS) == set(Role)
    assert all(ROLE_PERMISSIONS.values())
    granted = set().union(*ROLE_PERMISSIONS.values())
    assert granted | MACHINE_PERMISSIONS == set(Permission)
    assert not granted & MACHINE_PERMISSIONS  # no role ever holds a machine permission


@pytest.mark.parametrize("role", sorted(NO_CONTENT_ROLES))
def test_system_admins_and_auditors_never_reach_document_content(role: Role) -> None:
    assert not ROLE_PERMISSIONS[role] & CONTENT_PERMISSIONS


def test_a_senior_verifier_can_do_everything_an_operator_can() -> None:
    assert ROLE_PERMISSIONS[Role.OPERATOR] < ROLE_PERMISSIONS[Role.SENIOR_VERIFIER]


def test_permissions_of_several_roles_add_up() -> None:
    both = permissions_for(frozenset({Role.OPERATOR, Role.AUDITOR}))
    assert both == ROLE_PERMISSIONS[Role.OPERATOR] | ROLE_PERMISSIONS[Role.AUDITOR]
    assert permissions_for(frozenset()) == frozenset()


# ------------------------------------------------------------------ masking


@pytest.mark.parametrize(
    ("value", "pii", "shown"),
    [
        ("1990123456789", PiiClass.GOVERNMENT_ID, "••••••••••789"),
        ("০১৭১২৩৪৫৬৭৮", PiiClass.CONTACT, "••••••••৬৭৮"),
        ("rahim@example.test", PiiClass.CONTACT, "•••••••••••••••est"),
        ("250000", PiiClass.FINANCIAL, "•••000"),
        ("12", PiiClass.FINANCIAL, "••"),
        ("কৃষ্ণ", PiiClass.FINANCIAL, "••"),  # two clusters: never split a letter from its sign
        ("Rahim Uddin", PiiClass.PERSONAL, "Rahim Uddin"),
        ("x", PiiClass.NONE, "x"),
    ],
)
def test_masking_defaults(value: str, pii: PiiClass, shown: str) -> None:
    assert mask(value, pii) == shown


def test_which_classes_are_masked() -> None:
    assert {p for p in PiiClass if is_masked(p)} == {
        PiiClass.GOVERNMENT_ID,
        PiiClass.FINANCIAL,
        PiiClass.CONTACT,
    }


@given(st.text(max_size=40))
def test_a_mask_reveals_only_the_last_three_clusters(value: str) -> None:
    shown = mask(value, PiiClass.GOVERNMENT_ID)
    parts = clusters(value)
    tail = "".join(parts[-3:]) if len(parts) > 3 else ""
    assert shown.endswith(tail)
    hidden = shown[: len(shown) - len(tail)]
    assert hidden == MASK_CHAR * (len(parts) - (3 if tail else 0))  # nothing else shows


def test_clusters_keep_combining_marks_and_conjuncts_together() -> None:
    assert clusters("কৃষ্ণ") == ["কৃ", "ষ্ণ"]
    assert clusters("éa") == ["é", "a"]
    assert "".join(clusters("ক্ষমা")) == "ক্ষমা"
