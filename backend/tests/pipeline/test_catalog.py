"""The registry-backed form catalog (plan §5.8; ADR 0029 addendum)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from ocricr.core.ids import TenantId
from ocricr.pipeline.catalog import CatalogError, RegistryFormCatalog, catalog_form

FORM = Path(__file__).resolve().parents[3] / "forms" / "demo-aof"
TEXT = (FORM / "form.yaml").read_text(encoding="utf-8")
FILES = {p: (FORM / p).read_bytes() for p in ("template/page-1.png", "template/page-2.png")}
RETIRED = TEXT.replace('version: "1.0.0"', 'version: "0.9.0"')
assert RETIRED != TEXT
KEY = ("demo_bank.aof_individual", "1.0.0")


class Source:
    def __init__(self) -> None:
        self.forms: list[tuple[str, str, Mapping[str, bytes]]] = [("published", TEXT, FILES)]
        self.revision_calls = self.package_calls = 0

    def revision(self, tenant: TenantId) -> str:
        self.revision_calls += 1
        return str(len(self.forms)) + "".join(status for status, _, _ in self.forms)

    def packages(self, tenant: TenantId) -> list[tuple[str, str, Mapping[str, bytes]]]:
        self.package_calls += 1
        return list(self.forms)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_published_forms_identify_and_retired_ones_finish_their_documents() -> None:
    source = Source()
    source.forms.append(("retired", RETIRED, FILES))
    catalog = RegistryFormCatalog(source)
    tenant = TenantId.new()
    assert [f.key for f in catalog.forms(tenant)] == [KEY]
    assert catalog.form(tenant, "demo_bank.aof_individual", "0.9.0") is not None
    assert catalog.form(tenant, "demo_bank.aof_individual", "2.0.0") is None


def test_changes_are_picked_up_after_the_refresh_window_only_when_the_revision_moves() -> None:
    source, clock = Source(), Clock()
    catalog = RegistryFormCatalog(source, refresh_seconds=30, monotonic=clock)
    tenant = TenantId.new()
    catalog.forms(tenant)
    assert (source.revision_calls, source.package_calls) == (1, 1)
    clock.now = 10
    catalog.forms(tenant)
    assert source.revision_calls == 1  # within the window: not even the cheap check
    clock.now = 31
    catalog.forms(tenant)
    assert (source.revision_calls, source.package_calls) == (2, 1)  # unchanged: no reload
    source.forms = [("retired", TEXT, FILES)]
    clock.now = 62
    assert catalog.forms(tenant) == ()
    assert source.package_calls == 2
    assert catalog.form(tenant, *KEY) is not None


def test_each_tenant_has_its_own_forms() -> None:
    source = Source()
    catalog = RegistryFormCatalog(source)
    catalog.forms(TenantId.new())
    catalog.forms(TenantId.new())
    assert source.package_calls == 2


@pytest.mark.parametrize(
    "files",
    [
        {"template/page-1.png": FILES["template/page-1.png"]},
        {**FILES, "template/page-2.png": b"\x89PNG\r\n\x1a\nother"},
    ],
    ids=["missing", "changed"],
)
def test_template_integrity_is_checked_when_loading(files: Mapping[str, bytes]) -> None:
    with pytest.raises(CatalogError):
        catalog_form(TEXT, files)
