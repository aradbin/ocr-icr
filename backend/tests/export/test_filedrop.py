"""File-drop exporter: confined, atomic, idempotent (ADR 0032)."""

from __future__ import annotations

import os
import stat
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ocricr.admin.api import DestinationView
from ocricr.core.ids import DeliveryId, DestinationId, DocumentId, TenantId
from ocricr.export.api import Delivery, DeliveryError, FileDropExporter, Payload

from .contract import check_exporter

T0 = datetime(2026, 11, 29, 9, 0, tzinfo=UTC)
TENANT = TenantId.new()
PAYLOAD = Payload.of('{"synthetic":"রহিম"}'.encode(), "application/json", "json")


def destination(folder: str | None = "cbs/aof") -> DestinationView:
    return DestinationView(
        DestinationId.new(),
        "CBS",
        "file_drop",
        "json",
        None,
        True,
        folder,
        (),
        "plain",
        "active",
        T0,
        T0,
    )


def delivery(folder: str | None = "cbs/aof", tenant: TenantId = TENANT) -> Delivery:
    return Delivery(tenant, DeliveryId.new(), DocumentId.new(), destination(folder))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / str(TENANT)).mkdir()  # the installer creates each tenant's directory
    return tmp_path


def files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.is_file())


def test_the_file_drop_passes_the_exporter_contract(root: Path) -> None:
    target = delivery()
    folder = root / str(TENANT) / "cbs" / "aof"
    receipt = check_exporter(
        FileDropExporter(root),
        target,
        PAYLOAD,
        lambda: [p.read_bytes() for p in files(folder)],
        failing=delivery(tenant=TenantId.new()),  # no directory for this tenant
    )
    assert receipt.target == f"{target.document_id}.{target.delivery_id}.json"
    assert receipt.response_status is None
    (written,) = files(folder)
    assert written.name == receipt.target
    assert stat.S_IMODE(written.stat().st_mode) == 0o640
    assert stat.S_IMODE(folder.stat().st_mode) == 0o750
    assert not [p for p in folder.iterdir() if p.name.startswith(".tmp-")]


def test_without_a_drop_root_nothing_is_written() -> None:
    with pytest.raises(DeliveryError) as refused:
        FileDropExporter(None).deliver(delivery(), PAYLOAD)
    assert (str(refused.value.reason), refused.value.retryable) == ("drop_root_unset", False)


def test_the_root_must_be_absolute() -> None:
    with pytest.raises(ValueError, match="absolute"):
        FileDropExporter(Path("relative/drop"))


def test_a_missing_tenant_directory_is_retried_not_created(tmp_path: Path) -> None:
    with pytest.raises(DeliveryError) as refused:
        FileDropExporter(tmp_path).deliver(delivery(), PAYLOAD)
    assert (str(refused.value.reason), refused.value.retryable) == (
        "drop_folder_unavailable",
        True,
    )
    assert not (tmp_path / str(TENANT)).exists()


def test_a_symlink_out_of_the_tenant_directory_is_refused(root: Path, tmp_path: Path) -> None:
    other = tmp_path / "other-tenant"
    other.mkdir()
    (root / str(TENANT) / "cbs").symlink_to(other)
    with pytest.raises(DeliveryError) as refused:
        FileDropExporter(root).deliver(delivery(), PAYLOAD)
    assert str(refused.value.reason) == "drop_folder_unavailable"
    assert list(other.iterdir()) == []


def test_a_file_in_the_way_of_the_folder_is_refused(root: Path) -> None:
    (root / str(TENANT) / "cbs").write_bytes(b"not a folder")
    with pytest.raises(DeliveryError) as refused:
        FileDropExporter(root).deliver(delivery(), PAYLOAD)
    assert str(refused.value.reason) == "drop_folder_unavailable"


def test_a_failed_write_leaves_no_temporary_file(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises(DeliveryError) as refused:
        FileDropExporter(root).deliver(delivery(), PAYLOAD)
    assert (str(refused.value.reason), refused.value.retryable) == ("drop_write_failed", True)
    folder = root / str(TENANT) / "cbs" / "aof"
    assert list(folder.iterdir()) == []


def test_a_destination_without_a_folder_is_invalid(root: Path) -> None:
    target = replace(delivery(), destination=destination(None))
    with pytest.raises(DeliveryError) as refused:
        FileDropExporter(root).deliver(target, PAYLOAD)
    assert str(refused.value.reason) == "destination_invalid"
