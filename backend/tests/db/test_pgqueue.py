"""PostgreSQL queue specifics beyond the shared contract (ADR 0005 addendum)."""

from __future__ import annotations

import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import timedelta
from enum import StrEnum

import pytest
from sqlalchemy import Engine, text

from ocricr.core.clock import FakeClock, SystemClock
from ocricr.core.ids import DocumentId, JobId, TenantId
from ocricr.core.pgqueue import PostgresJobQueue, decode_payload, encode_payload
from ocricr.core.queue import JobSpec, JobState
from ocricr.core.safe import SafeStr

from ..conftest import PgDatabase

KIND = "pipeline.crop"
LEASE = timedelta(seconds=30)


class Stage(StrEnum):
    CROP = "crop"


@pytest.fixture
def empty_queue(migrated: PgDatabase) -> PgDatabase:
    with migrated.admin.begin() as conn:
        conn.execute(text("TRUNCATE core_jobs"))
    return migrated


def test_concurrent_workers_never_share_a_job(empty_queue: PgDatabase) -> None:
    engine = empty_queue.engine()
    queue = PostgresJobQueue(engine, SystemClock())
    tenant = TenantId.new()
    expected = {queue.enqueue(JobSpec(KIND, tenant, f"job-{i}")) for i in range(200)}
    done: Counter[JobId] = Counter()
    lock = threading.Lock()

    def work() -> None:
        own_engine = empty_queue.engine()
        own = PostgresJobQueue(own_engine, SystemClock())
        try:
            while (job := own.claim([KIND], lease=LEASE)) is not None:
                own.complete(job)
                with lock:
                    done[job.job_id] += 1
        finally:
            own_engine.dispose()

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    engine.dispose()
    assert set(done) == expected
    assert max(done.values()) == 1


def test_enqueue_in_caller_transaction_rolls_back_with_it(empty_queue: PgDatabase) -> None:
    engine = empty_queue.engine()
    queue = PostgresJobQueue(engine, FakeClock())
    tenant = TenantId.new()

    job_ids: list[JobId] = []
    conn = engine.connect()
    transaction = conn.begin()
    job_ids.append(queue.enqueue(JobSpec(KIND, tenant, "with-state-change"), conn=conn))
    transaction.rollback()  # the caller's state change failed
    conn.close()
    (job_id,) = job_ids
    with pytest.raises(Exception, match="unknown job"):
        queue.state(job_id)
    engine.dispose()


def test_enum_values_arrive_as_safe_strings() -> None:
    decoded = decode_payload(encode_payload({"stage": Stage.CROP}))
    assert decoded == {"stage": "crop"}
    assert type(decoded["stage"]) is SafeStr


def test_codec_rejects_what_it_cannot_round_trip() -> None:
    with pytest.raises(ValueError, match="finite"):
        encode_payload({"x": float("nan")})
    with pytest.raises(ValueError, match="encoding"):
        decode_payload({"x": {"$unknown": 1}})


def test_jobs_table_holds_references_only(empty_queue: PgDatabase, app_engine: Engine) -> None:
    queue = PostgresJobQueue(app_engine, FakeClock())
    doc = DocumentId.new()
    queue.enqueue(JobSpec(KIND, TenantId.new(), "ref", {"document_id": doc}))
    with empty_queue.admin.connect() as conn:
        stored = conn.execute(text("SELECT payload::text FROM core_jobs")).scalar_one()
    assert str(doc) in stored


def test_app_role_cannot_delete_jobs(empty_queue: PgDatabase, app_engine: Engine) -> None:
    with pytest.raises(Exception, match="permission denied"), app_engine.begin() as conn:
        conn.execute(text("DELETE FROM core_jobs"))


def test_dead_letter_survives_in_state(empty_queue: PgDatabase, app_engine: Engine) -> None:
    queue = PostgresJobQueue(app_engine, FakeClock())
    tenant = TenantId.new()
    job_id = queue.enqueue(JobSpec(KIND, tenant, "dies", max_attempts=1))
    claimed = queue.claim([KIND], lease=LEASE)
    assert claimed is not None
    assert queue.fail(claimed, reason=SafeStr("decode_failed"), retryable=True) is JobState.DEAD
    assert queue.dead_letters(tenant) == [(job_id, "decode_failed")]


_HANGING_WORKER = """
import sys, time
from datetime import timedelta
from ocricr.core.clock import SystemClock
from ocricr.core.config import DatabaseSettings, Environment
from ocricr.core.db import make_engine
from ocricr.core.pgqueue import PostgresJobQueue

settings = DatabaseSettings.model_validate_json(sys.argv[1])
queue = PostgresJobQueue(make_engine(settings, Environment.TEST), SystemClock())
job = queue.claim(["pipeline.crop"], lease=timedelta(seconds=1))
print("claimed" if job else "none", flush=True)
time.sleep(60)
"""


def test_killed_worker_job_is_reclaimed_after_its_lease(empty_queue: PgDatabase) -> None:
    """A worker killed with SIGKILL mid-job: the job comes back after the lease, as attempt 2."""
    engine = empty_queue.engine()
    queue = PostgresJobQueue(engine, SystemClock())
    job_id = queue.enqueue(JobSpec(KIND, TenantId.new(), "killed"))
    worker = subprocess.Popen(  # noqa: S603 - fixed code, our own interpreter
        [sys.executable, "-c", _HANGING_WORKER, empty_queue.settings.model_dump_json()],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert worker.stdout is not None
        line = worker.stdout.readline().strip()
        assert line == "claimed", worker.stderr.read() if worker.stderr else ""
        worker.send_signal(signal.SIGKILL)
        worker.wait(timeout=10)
        assert queue.claim([KIND], lease=LEASE) is None  # still leased
        time.sleep(1.2)
        again = queue.claim([KIND], lease=LEASE)
        assert again is not None
        assert (again.job_id, again.attempt) == (job_id, 2)
        queue.complete(again)
    finally:
        worker.kill()
        worker.wait()
        for stream in (worker.stdout, worker.stderr):
            if stream is not None:
                stream.close()
        engine.dispose()
