"""Watched-folder sources: configuration via the API, and the poller, on PostgreSQL (ADR 0039)."""

from __future__ import annotations

import os
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, insert, select, text

from ocricr.admin.api import SourceRegistry, bootstrap, bundle_from_directory
from ocricr.admin.sources import check_folder
from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.ratelimit import Unlimited
from ocricr.core.audit import AuditLog
from ocricr.core.clock import FakeClock
from ocricr.core.crypto import AesKek, DataKeyRing, EncryptedObjectStore, KekRing, ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.fsstore import FilesystemObjectStore
from ocricr.core.ids import SourceId, TenantId, UserId
from ocricr.core.permissions import Role
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.tables import core_tenants
from ocricr.core.tenancy import tenant_scope
from ocricr.ingestion.api import (
    Channel,
    FolderWatcher,
    Intake,
    IntakeLimits,
    WatchedFolder,
    WatchLeader,
    watch_loop,
)
from ocricr.ingestion.tables import ingestion_batches, ingestion_uploads
from ocricr.pipeline.api import PageRegistry

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from .test_change_requests import ADMINS, People

MODULE = "db/test_sources.py"
FORM = Path(__file__).resolve().parents[3] / "forms" / "demo-aof"
PDF = b"%PDF-1.7\n" + b"1" * 5000
NAME = "অ্যাকাউন্ট খোলার ফর্ম ১.pdf"


class Env:
    def __init__(self, app_engine: Engine, owner: Engine, root: Path) -> None:
        self.clock = FakeClock(datetime(2026, 11, 28, 9, 0, tzinfo=UTC))
        self.people = People(self.clock)
        self.tenant = TenantId.new()
        self.engine = app_engine
        with owner.begin() as conn:  # created at installation
            code = f"t-{self.tenant.uuid.hex[-12:]}"
            conn.execute(insert(core_tenants).values(id=self.tenant, code=code, display_name="T"))
        bootstrap(owner, self.clock, self.tenant, [ADMINS])
        keys = DataKeyRing(app_engine, KekRing(AesKek(os.urandom(32))))
        self.cipher = ValueCipher(keys)
        self.store = EncryptedObjectStore(FilesystemObjectStore(root / "objects"), keys)
        self.audit = AuditLog(self.clock)
        config = ApiConfig(
            Unlimited(),
            CollectorRegistry(),
            authenticator=self.people,
            engine=app_engine,
            store=self.store,
            cipher=self.cipher,
            audit=self.audit,
            clock=self.clock,
        )
        self.app = create_app(config, routers())
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.maker, self.checker = UserId.new(), UserId.new()
        self.root = root / "watch"
        self.root.mkdir()

    @property
    def intake(self) -> Intake:
        intake: Intake = self.app.state.intake
        return intake

    def as_(self, user: UserId, role: Role = Role.CONFIG_ADMIN, minutes: int = 1) -> TestClient:
        self.people.who = (self.tenant, user, role, minutes)
        return self.client

    def propose(self, slug: str, **body: Any) -> Any:
        body.setdefault("reason", "Scanner share of the Motijheel branch")
        return self.as_(self.maker).post(f"/api/v1/change-requests/{slug}", json=body)

    def change(self, slug: str, **body: Any) -> dict[str, Any]:
        proposed = self.propose(slug, **body)
        assert proposed.status_code == 201, proposed.text
        change: dict[str, Any] = proposed.json()
        url = f"/api/v1/change-requests/{slug}/{change['id']}/approve"
        approved = self.as_(self.checker).post(url)
        assert approved.json()["status"] == "approved", approved.text
        return change

    def sources(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = (
            self.as_(self.checker, Role.AUDITOR).get("/api/v1/ingestion-sources").json()
        )
        return result

    def watcher(
        self, sources: Sequence[WatchedFolder] | None = None, **kwargs: Any
    ) -> FolderWatcher:
        provider = SourceRegistry(self.engine) if sources is None else Fixed(sources)
        return FolderWatcher(
            kwargs.pop("intake", self.intake),
            provider,
            self.root,
            PageRegistry.pending,
            self.audit,
            CollectorRegistry(),
        )

    def folder(self, source: WatchedFolder, tenant: TenantId | None = None) -> Path:
        path = self.root / str(tenant or self.tenant) / source.folder
        path.mkdir(parents=True, exist_ok=True)
        return path

    def source(self, folder: str = "motijheel/aof", **changes: Any) -> WatchedFolder:
        values: dict[str, Any] = {
            "tenant": self.tenant,
            "source_id": SourceId.new(),
            "folder": folder,
            "form_hint": None,
            "max_pending_pages": 1000,
            "delete_after": False,
            **changes,
        }
        return WatchedFolder(**values)

    def uploads(self) -> list[Any]:
        with tenant_scope(self.tenant), tenant_transaction(self.engine) as conn:
            return list(
                conn.execute(
                    select(
                        ingestion_uploads,
                        ingestion_batches.c.channel,
                        ingestion_batches.c.status.label("batch_status"),
                        ingestion_batches.c.source_id,
                        ingestion_batches.c.form_hint,
                    )
                    .join(ingestion_batches, ingestion_batches.c.id == ingestion_uploads.c.batch_id)
                    .order_by(ingestion_uploads.c.created_at)
                ).all()
            )


class Fixed:
    def __init__(self, sources: Sequence[WatchedFolder]) -> None:
        self.sources = list(sources)

    def watched(self) -> Sequence[WatchedFolder]:
        return self.sources


@pytest.fixture
def env(app_engine: Engine, owner_engine: Engine, tmp_path: Path) -> Env:
    return Env(app_engine, owner_engine, tmp_path)


def files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.is_file())


# ---------------------------------------------------------------- configuration


def test_source_is_created_changed_and_disabled_with_four_eyes(env: Env) -> None:
    env.change("source-create", name="Motijheel AOF", folder="motijheel/aof")
    (source,) = env.sources()
    assert (source["folder"], source["status"], source["after_success"]) == (
        "motijheel/aof",
        "active",
        "move",
    )
    own = env.propose(
        "source-update",
        source_id=source["id"],
        name="Motijheel AOF",
        folder="motijheel/aof",
        max_pending_pages=50,
    )
    assert own.status_code == 201
    assert own.json()["diff"] == {
        "update": {
            "source_id": source["id"],
            "changes": {"max_pending_pages": {"from": 2000, "to": 50}},
        }
    }
    self_approval = env.as_(env.maker).post(
        f"/api/v1/change-requests/source-update/{own.json()['id']}/approve"
    )
    assert self_approval.status_code == 403
    env.as_(env.checker).post(f"/api/v1/change-requests/source-update/{own.json()['id']}/approve")
    assert env.sources()[0]["max_pending_pages"] == 50
    env.change("source-disable", source_id=source["id"])
    assert env.sources()[0]["status"] == "disabled"
    assert [w for w in SourceRegistry(env.engine).watched() if w.tenant == env.tenant] == []
    again = env.propose("source-disable", source_id=source["id"])
    assert (again.status_code, again.json()["code"]) == (422, "source_not_active")
    # the folder is free again once its source is disabled
    env.change("source-create", name="Motijheel AOF", folder="motijheel/aof")
    assert [s["status"] for s in env.sources()] == ["active", "disabled"]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"folder": "motijheel"}, "source_folder_overlaps"),
        ({"folder": "motijheel/aof/2026"}, "source_folder_overlaps"),
        ({"folder": "MOTIJHEEL/AOF"}, "source_folder_overlaps"),
        ({"name": "Motijheel AOF", "folder": "gulshan"}, "source_name_taken"),
        ({"form_hint": "no_such.form"}, "form_hint_unknown"),
    ],
)
def test_invalid_sources_are_refused(env: Env, body: dict[str, Any], code: str) -> None:
    env.change("source-create", name="Motijheel AOF", folder="motijheel/aof")
    proposal = {"name": "Other", "folder": "other", **body}
    refused = env.propose("source-create", **proposal)
    assert (refused.status_code, refused.json()["code"]) == (422, code)


@pytest.mark.parametrize(
    "folder",
    [
        "/etc",
        "../other-tenant",
        "a/../../b",
        ".hidden",
        "a//b",
        "a/b/c/d/e",
        "inbox/processing",
        "done",
        "a\\b",
        "",
        "a/",
        "x" * 65,
    ],
)
def test_folders_must_be_plain_relative_paths(env: Env, folder: str) -> None:
    with pytest.raises(ValueError, match=r"folder|reserved"):
        check_folder(folder)
    refused = env.propose("source-create", name="Bad", folder=folder)
    assert refused.status_code == 422


def test_form_hint_must_be_a_published_form(env: Env) -> None:
    upload = env.as_(env.maker).post(
        "/api/v1/forms", json={**bundle_from_directory(FORM).model_dump(), "reason": "AOF"}
    )
    env.as_(env.checker).post(f"/api/v1/change-requests/form-publish/{upload.json()['id']}/approve")
    env.change("source-create", name="AOF", folder="aof", form_hint="demo_bank.aof_individual")
    assert env.sources()[0]["form_hint"] == "demo_bank.aof_individual"


def test_only_config_admins_propose_and_approve(env: Env) -> None:
    for role in (Role.SYSTEM_ADMIN, Role.AUDITOR, Role.OPERATOR):
        refused = env.as_(env.maker, role).post(
            "/api/v1/change-requests/source-create",
            json={"name": "X", "folder": "x", "reason": "x"},
        )
        assert refused.status_code == 403, role
    assert env.as_(env.maker, Role.OPERATOR).get("/api/v1/ingestion-sources").status_code == 403


def test_another_tenant_sees_and_decides_nothing(env: Env, owner_engine: Engine) -> None:
    env.change("source-create", name="Motijheel AOF", folder="motijheel/aof")
    pending = env.propose("source-disable", source_id=env.sources()[0]["id"]).json()
    other = TenantId.new()
    bootstrap(owner_engine, env.clock, other, [ADMINS])
    env.people.who = (other, UserId.new(), Role.CONFIG_ADMIN, 1)
    assert env.client.get("/api/v1/ingestion-sources").json() == []
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert len(covered) == 9
    for method, path in sorted(covered):
        url = path.replace("{change_id}", pending["id"])
        body = {"note": "x"} if path.endswith("/reject") else None
        response = env.client.request(method, url, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
    assert env.sources()[0]["status"] == "active"


# ---------------------------------------------------------------- the watcher


def test_a_file_is_picked_up_once_stable(env: Env, migrated: PgDatabase) -> None:
    env.change("source-create", name="AOF", folder="motijheel/aof", max_pending_pages=100)
    (watched,) = [w for w in SourceRegistry(env.engine).watched() if w.tenant == env.tenant]
    folder = env.folder(watched)
    (folder / NAME).write_bytes(PDF[:1000])
    watcher = env.watcher()
    watcher.poll()  # first sight
    with (folder / NAME).open("ab") as f:  # still being written
        f.write(PDF[1000:])
    watcher.poll()
    assert files(folder) == [NAME]
    watcher.poll()  # unchanged since the last poll
    assert files(folder) == []
    (done,) = files(folder / "done")
    assert done.endswith("_" + NAME)
    (upload,) = env.uploads()
    assert (upload.status, upload.size, upload.channel) == ("received", len(PDF), "watched_folder")
    assert (upload.batch_status, upload.source_id) == ("submitted", watched.source_id)
    assert upload.source_ref == done.split("_", 1)[0]
    with tenant_scope(env.tenant):
        assert env.intake.original_name(upload.id) == NAME
    with migrated.admin.begin() as conn:
        events = conn.execute(
            text("SELECT event_type, actor_kind FROM core_audit_events WHERE tenant_id = :t"),
            {"t": env.tenant.uuid},
        ).all()
    assert ("intake.upload_received", "system") in [tuple(e) for e in events]
    watcher.poll()
    assert len(env.uploads()) == 1


def test_only_regular_visible_files_are_taken(env: Env, tmp_path: Path) -> None:
    source = env.source()
    folder = env.folder(source)
    (folder / ".partial.pdf").write_bytes(PDF)
    (folder / "subfolder").mkdir()
    secret = tmp_path / "elsewhere.pdf"
    secret.write_bytes(PDF)
    (folder / "link.pdf").symlink_to(secret)
    watcher = env.watcher([source])
    watcher.poll()
    watcher.poll()
    assert env.uploads() == []
    assert sorted(p.name for p in folder.iterdir()) == [
        ".partial.pdf",
        "done",
        "failed",
        "link.pdf",
        "processing",
        "subfolder",
    ]


def test_too_large_files_go_to_failed_and_delete_after_success(env: Env) -> None:
    small = Intake(
        env.engine,
        env.store,
        PostgresJobQueue(env.engine, env.clock),
        env.cipher,
        env.clock,
        IntakeLimits(max_file_bytes=2000),
    )
    source = env.source(delete_after=True)
    folder = env.folder(source)
    (folder / "big.pdf").write_bytes(PDF)
    (folder / "small.pdf").write_bytes(PDF[:1500])
    watcher = env.watcher([source], intake=small)
    watcher.poll()
    watcher.poll()
    assert files(folder) == []
    assert files(folder / "done") == []  # deleted after success
    (failed,) = files(folder / "failed")
    assert failed.endswith("_big.pdf")
    assert sorted((u.status, u.reason) for u in env.uploads()) == [
        ("received", None),
        ("rejected", "file_too_large"),
    ]


def test_pickup_pauses_at_the_pending_pages_quota(env: Env) -> None:
    source = env.source(max_pending_pages=2)
    folder = env.folder(source)
    for i in range(3):
        (folder / f"{i}.pdf").write_bytes(PDF)
    watcher = env.watcher([source])
    watcher.poll()
    watcher.poll()
    assert files(folder) == ["2.pdf"]  # two uploads waiting to be decoded
    assert len(env.uploads()) == 2


def test_interrupted_files_are_finished_without_receiving_twice(env: Env) -> None:
    source = env.source()
    folder = env.folder(source)
    for sub in ("processing", "done", "failed"):
        (folder / sub).mkdir()
    # received, but the worker stopped before moving it
    (folder / "processing" / "0123456789abcdef_a.pdf").write_bytes(PDF)
    earlier = env.intake.create_batch(env.tenant, Channel.WATCHED_FOLDER, actor=source.source_id)
    env.intake.receive(env.tenant, earlier, [PDF], source_ref="0123456789abcdef")
    # moved there, but never received
    (folder / "processing" / "fedcba9876543210_b.pdf").write_bytes(PDF)
    # not ours
    (folder / "processing" / "dropped-by-hand.pdf").write_bytes(PDF)
    env.watcher([source]).poll()
    assert files(folder / "processing") == []
    assert files(folder / "done") == ["0123456789abcdef_a.pdf", "fedcba9876543210_b.pdf"]
    assert files(folder / "failed") == ["dropped-by-hand.pdf"]
    assert sorted(u.source_ref for u in env.uploads()) == ["0123456789abcdef", "fedcba9876543210"]


class BrokenStore:
    """Storage that fails once, as if it were down."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.failures = inner, 1

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def put_stream(self, *args: Any, **kwargs: Any) -> Any:
        if self.failures:
            self.failures -= 1
            raise OSError("storage down")
        return self.inner.put_stream(*args, **kwargs)


def test_a_failed_receive_is_retried_from_processing(env: Env) -> None:
    flaky = Intake(
        env.engine,
        BrokenStore(env.store),
        PostgresJobQueue(env.engine, env.clock),
        env.cipher,
        env.clock,
    )
    source = env.source()
    folder = env.folder(source)
    (folder / "a.pdf").write_bytes(PDF)
    watcher = env.watcher([source], intake=flaky)
    watcher.poll()
    watcher.poll()  # stable: moved to processing/, then storage fails
    assert len(files(folder / "processing")) == 1
    assert env.uploads() == []
    watcher.poll()
    assert files(folder / "processing") == []
    assert len(files(folder / "done")) == 1
    assert [u.status for u in env.uploads()] == ["received"]


def test_folders_outside_the_tenant_directory_are_not_read(env: Env, tmp_path: Path) -> None:
    other = TenantId.new()
    victim = env.folder(env.source("inbox"), tenant=other)
    (victim / "theirs.pdf").write_bytes(PDF)
    tenant_dir = env.root / str(env.tenant)
    tenant_dir.mkdir(exist_ok=True)
    (tenant_dir / "escape").symlink_to(victim)
    escaping = env.source("escape")
    missing = env.source("not-created")
    fine = env.source("fine")
    (env.folder(fine) / "ours.pdf").write_bytes(PDF)
    watcher = env.watcher([escaping, missing, fine])
    watcher.poll()
    watcher.poll()
    assert files(victim) == ["theirs.pdf"]
    assert not (victim / "processing").exists()
    assert len(env.uploads()) == 1


def test_only_one_worker_watches(app_engine: Engine) -> None:
    first, second = WatchLeader(app_engine), WatchLeader(app_engine)
    try:
        assert first.acquire()
        assert first.acquire()  # still held
        assert not second.acquire()
        first.release()
        assert second.acquire()
    finally:
        first.release()
        second.release()


class CountingWatcher:
    def __init__(self, stop: threading.Event, polls: int) -> None:
        self.stop, self.left, self.count = stop, polls, 0

    def poll(self) -> None:
        self.count += 1
        self.left -= 1
        if self.left == 0:
            self.stop.set()


def test_watch_loop_polls_as_leader_and_lets_go_on_stop(app_engine: Engine) -> None:
    stop = threading.Event()
    watcher = CountingWatcher(stop, 3)
    leader = WatchLeader(app_engine)
    watch_loop(watcher, leader, stop, 0.01)  # type: ignore[arg-type]
    assert watcher.count == 3
    other = WatchLeader(app_engine)
    try:
        assert other.acquire()  # released when the loop ended
    finally:
        other.release()


def test_a_follower_never_polls(app_engine: Engine) -> None:
    holder = WatchLeader(app_engine)
    assert holder.acquire()
    try:
        stop = threading.Event()
        watcher = CountingWatcher(stop, 1)
        timer = threading.Timer(0.2, stop.set)
        timer.start()
        watch_loop(watcher, WatchLeader(app_engine), stop, 0.01)  # type: ignore[arg-type]
        timer.join()
        assert watcher.count == 0
    finally:
        holder.release()


def test_names_that_are_not_utf8_are_still_received(env: Env) -> None:
    source = env.source()
    folder = env.folder(source)
    raw = os.fsencode(folder) + b"/scan-\xff\xfe.pdf"
    fd = os.open(raw, os.O_WRONLY | os.O_CREAT, 0o600)  # bytes path: not valid UTF-8
    os.write(fd, PDF)
    os.close(fd)
    watcher = env.watcher([source])
    watcher.poll()
    watcher.poll()
    (upload,) = env.uploads()
    with tenant_scope(env.tenant):
        assert env.intake.original_name(upload.id) == "scan-��.pdf"
    assert len(files(folder / "done")) == 1
