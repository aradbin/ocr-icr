"""Queue spike for ADR 0005: our PostgreSQL adapter (pg8000 and psycopg) versus Procrastinate.

Development-only. psycopg (LGPL) and Procrastinate are added to a throwaway environment, never to
the project's lockfile:

    uv run --with "psycopg[binary]==3.3.9" --with "procrastinate==3.12.0" \\
        python scripts/spikes/queue_benchmark.py --server postgresql://USER:PASS@HOST:PORT/postgres

It creates and drops its own database. Numbers from a shared or cloud machine are indicative only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import multiprocessing as mp
import secrets
import statistics
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

KIND = "bench.job"
LEASE = timedelta(seconds=60)


def _ours_engine(url: str, driver: str) -> Any:
    return create_engine(
        make_url(url).set(drivername=f"postgresql+{driver}"), hide_parameters=True, pool_size=2
    )


def _ours_worker(url: str, driver: str, out: Any) -> None:
    from ocricr.core.clock import SystemClock
    from ocricr.core.pgqueue import PostgresJobQueue

    engine = _ours_engine(url, driver)
    queue = PostgresJobQueue(engine, SystemClock())
    latencies, done = [], 0
    while True:
        t0 = time.perf_counter()
        job = queue.claim([KIND], lease=LEASE)
        latencies.append(time.perf_counter() - t0)
        if job is None:
            break
        queue.complete(job)
        done += 1
    engine.dispose()
    out.put((done, latencies))


def bench_ours(url: str, driver: str, jobs: int, workers: int) -> dict[str, float]:
    from ocricr.core.clock import SystemClock
    from ocricr.core.ids import DocumentId, TenantId
    from ocricr.core.pgqueue import PostgresJobQueue
    from ocricr.core.queue import JobSpec
    from ocricr.core.tables import core_jobs

    engine = _ours_engine(url, driver)
    with engine.begin() as conn:
        core_jobs.drop(conn, checkfirst=True)
        core_jobs.create(conn)
    queue = PostgresJobQueue(engine, SystemClock())
    tenant = TenantId.new()
    t0 = time.perf_counter()
    for i in range(jobs):
        queue.enqueue(JobSpec(KIND, tenant, f"k{i}", {"document_id": DocumentId.new()}))
    enqueue_s = time.perf_counter() - t0
    engine.dispose()
    return {"enqueue_per_s": jobs / enqueue_s, **_run_workers(_ours_worker, (url, driver), workers)}


def _run_workers(target: Any, args: tuple[Any, ...], workers: int) -> dict[str, float]:
    ctx = mp.get_context("spawn")
    out = ctx.Queue()
    procs = [ctx.Process(target=target, args=(*args, out)) for _ in range(workers)]
    t0 = time.perf_counter()
    for p in procs:
        p.start()
    results = [out.get() for _ in procs]
    for p in procs:
        p.join()
    elapsed = time.perf_counter() - t0
    done = sum(r[0] for r in results)
    lat = sorted(x for r in results for x in r[1])
    return {
        "processed": done,
        "claim_complete_per_s": done / elapsed,
        "claim_p50_ms": 1000 * statistics.median(lat),
        "claim_p95_ms": 1000 * lat[int(0.95 * (len(lat) - 1))],
    }


def _procrastinate_app(url: str) -> Any:
    import procrastinate

    u = make_url(url)
    return procrastinate.App(
        connector=procrastinate.PsycopgConnector(
            conninfo=f"host={u.host} port={u.port} dbname={u.database} user={u.username} "
            f"password={u.password}"
        )
    )


def _procrastinate_worker(url: str, out: Any) -> None:
    async def run() -> tuple[int, list[float]]:
        from procrastinate.jobs import Status

        app = _procrastinate_app(url)
        async with app.open_async():
            manager = app.job_manager
            worker_id = await manager.register_worker()
            latencies, done = [], 0
            while True:
                t0 = time.perf_counter()
                job = await manager.fetch_job(queues=None, worker_id=worker_id)
                latencies.append(time.perf_counter() - t0)
                if job is None:
                    break
                await manager.finish_job(job, Status.SUCCEEDED, delete_job=False)
                done += 1
            return done, latencies

    out.put(asyncio.run(run()))


def bench_procrastinate(url: str, jobs: int, workers: int) -> dict[str, float]:
    from procrastinate.jobs import Job

    async def setup_and_defer() -> float:
        app = _procrastinate_app(url)
        async with app.open_async():
            await app.schema_manager.apply_schema_async()
            t0 = time.perf_counter()
            for i in range(jobs):
                await app.job_manager.defer_job_async(
                    Job(
                        queue="default",
                        lock=None,
                        queueing_lock=f"k{i}",
                        task_name=KIND,
                        task_kwargs={"document_id": f"doc_{secrets.token_hex(16)}"},
                    )
                )
            return time.perf_counter() - t0

    enqueue_s = asyncio.run(setup_and_defer())
    return {
        "enqueue_per_s": jobs / enqueue_s,
        **_run_workers(_procrastinate_worker, (url,), workers),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", required=True, help="superuser URL to a maintenance database")
    parser.add_argument("--jobs", type=int, default=2000)
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 4])
    args = parser.parse_args()

    server = create_engine(
        make_url(args.server).set(drivername="postgresql+pg8000"), isolation_level="AUTOCOMMIT"
    )
    results: dict[str, Any] = {}
    for workers in args.workers:
        for name in ("ours-pg8000", "ours-psycopg", "procrastinate"):
            db = f"queuebench_{secrets.token_hex(4)}"
            with server.connect() as conn:
                conn.execute(text(f"CREATE DATABASE {db} ENCODING 'UTF8' TEMPLATE template0"))
            url = str(make_url(args.server).set(database=db).render_as_string(hide_password=False))
            try:
                if name == "procrastinate":
                    r = bench_procrastinate(url, args.jobs, workers)
                else:
                    r = bench_ours(url, name.split("-")[1], args.jobs, workers)
            finally:
                with server.connect() as conn:
                    conn.execute(text(f"DROP DATABASE {db} WITH (FORCE)"))
            results[f"{name} workers={workers}"] = {k: round(v, 2) for k, v in r.items()}
            print(  # noqa: T201 - command-line report
                f"{name:14} workers={workers}: {results[f'{name} workers={workers}']}", flush=True
            )
    print(json.dumps(results, indent=2))  # noqa: T201 - command-line report


if __name__ == "__main__":
    main()
