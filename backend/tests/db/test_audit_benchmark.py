"""Audit append throughput (plan §5.13; ADR 0028). Opt-in: ``OCRICR_BENCH=1``.

One tenant's appends are serialized by the lock on its chain head; this measures whether that
keeps up with "every view is audited" at peak load. Cloud and CI numbers are indicative only.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import pytest
from sqlalchemy import Engine

from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType, verify
from ocricr.core.clock import SystemClock
from ocricr.core.ids import TenantId, UserId

from ..conftest import PgDatabase

pytestmark = pytest.mark.skipif(not os.environ.get("OCRICR_BENCH"), reason="OCRICR_BENCH not set")
SECONDS = 5.0


def _run(engine: Engine, tenants: list[TenantId], threads: int) -> float:
    audit = AuditLog(SystemClock())
    stop = time.perf_counter() + SECONDS
    counts = [0] * threads

    def work(i: int) -> None:
        tenant = tenants[i % len(tenants)]
        event = AuditEvent(AuditType.LOGIN, ActorKind.USER, actor=UserId.new())
        while time.perf_counter() < stop:
            audit.record(engine, tenant, event)
            counts[i] += 1

    workers = [threading.Thread(target=work, args=(i,)) for i in range(threads)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    return sum(counts) / SECONDS


@pytest.mark.parametrize(("threads", "tenants"), [(1, 1), (4, 1), (16, 1), (16, 16)])
def test_append_throughput(app_engine: Engine, threads: int, tenants: int) -> None:
    ids = [TenantId.new() for _ in range(tenants)]
    rate = _run(app_engine, ids, threads)
    sys.stdout.write(f"\naudit appends: {threads} threads, {tenants} tenant(s): {rate:.0f}/s\n")
    assert all(verify(app_engine, t).ok for t in ids)


_CHILD = """
import sys, time
from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.clock import SystemClock
from ocricr.core.config import DatabaseSettings, Environment
from ocricr.core.db import make_engine
from ocricr.core.ids import TenantId, UserId
settings = DatabaseSettings.model_validate_json(sys.argv[1])
engine = make_engine(settings, Environment.TEST)
audit, tenant = AuditLog(SystemClock()), TenantId.parse(sys.argv[2])
event = AuditEvent(AuditType.LOGIN, ActorKind.USER, actor=UserId.new())
count, stop = 0, time.perf_counter() + float(sys.argv[3])
while time.perf_counter() < stop:
    audit.record(engine, tenant, event)
    count += 1
sys.stdout.write(str(count))
"""


@pytest.mark.parametrize(("processes", "tenants"), [(4, 1), (4, 4)])
def test_append_throughput_across_processes(
    migrated: PgDatabase, app_engine: Engine, processes: int, tenants: int
) -> None:
    """Several api nodes or workers: shows whether one tenant's chain lock is the limit."""
    ids = [TenantId.new() for _ in range(tenants)]
    config = migrated.settings.model_dump_json()
    children = [
        subprocess.Popen(  # noqa: S603 - our own interpreter and code
            [sys.executable, "-c", _CHILD, config, str(ids[i % tenants]), str(SECONDS)],
            stdout=subprocess.PIPE,
            text=True,
        )
        for i in range(processes)
    ]
    total = sum(int(child.communicate(timeout=120)[0]) for child in children)
    sys.stdout.write(
        f"\naudit appends: {processes} processes, {tenants} tenant(s): {total / SECONDS:.0f}/s\n"
    )
    assert all(verify(app_engine, t).ok for t in ids)
