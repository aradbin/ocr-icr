"""Benchmark registry, runner and comparison."""

from __future__ import annotations

import gc
import platform
import resource
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict

from evalharness.stats import percentile


@dataclass(frozen=True, slots=True)
class Benchmark:
    name: str
    setup: Callable[[], Any]
    """Runs once, untimed; its result is passed to ``run``."""
    run: Callable[[Any], object]
    repeats: int = 10
    warmup: int = 1


@dataclass(slots=True)
class Registry:
    benchmarks: dict[str, Benchmark] = field(default_factory=dict)

    def add(self, benchmark: Benchmark) -> None:
        if benchmark.name in self.benchmarks:
            raise ValueError(f"duplicate benchmark {benchmark.name!r}")
        self.benchmarks[benchmark.name] = benchmark


class Timing(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    repeats: int
    median_s: float
    p95_s: float
    min_s: float


class PerfReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    python: str
    machine: str
    peak_rss_mb: float
    benchmarks: dict[str, Timing]


def run(registry: Registry, only: str | None = None) -> PerfReport:
    results = {}
    for name, bench in sorted(registry.benchmarks.items()):
        if only and only not in name:
            continue
        state = bench.setup()
        for _ in range(bench.warmup):
            bench.run(state)
        times = []
        for _ in range(bench.repeats):
            gc.collect()
            start = time.perf_counter()
            bench.run(state)
            times.append(time.perf_counter() - start)
        results[name] = Timing(
            repeats=bench.repeats,
            median_s=percentile(times, 50),
            p95_s=percentile(times, 95),
            min_s=min(times),
        )
    return PerfReport(
        python=platform.python_version(),
        machine=f"{platform.machine()} {platform.processor() or ''}".strip(),
        peak_rss_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
        benchmarks=results,
    )


class Comparison(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    base_s: float | None
    head_s: float | None
    change: float | None
    regression: bool


def best_of(reports: list[PerfReport]) -> dict[str, float]:
    """Lowest median per benchmark over several runs: interference only ever makes runs slower."""
    best: dict[str, float] = {}
    for report in reports:
        for name, timing in report.benchmarks.items():
            best[name] = min(best.get(name, timing.median_s), timing.median_s)
    return best


def compare(
    base: list[PerfReport],
    head: list[PerfReport],
    threshold: float = 0.10,
    min_delta_s: float = 0.002,
) -> list[Comparison]:
    """A regression is a slowdown above ``threshold`` (relative) and ``min_delta_s`` (absolute)."""
    b, h = best_of(base), best_of(head)
    out = []
    for name in sorted(set(b) | set(h)):
        base_s, head_s = b.get(name), h.get(name)
        change = None if base_s is None or head_s is None else head_s / base_s - 1
        regression = (
            change is not None
            and base_s is not None
            and head_s is not None
            and change > threshold
            and head_s - base_s > min_delta_s
        )
        out.append(
            Comparison(
                name=name, base_s=base_s, head_s=head_s, change=change, regression=regression
            )
        )
    return out


def render_comparison(rows: list[Comparison], threshold: float) -> str:
    def fmt(v: float | None) -> str:
        return "-" if v is None else f"{v * 1000:.2f} ms"

    lines = [
        f"## Performance (regression: > {threshold:.0%} slower and > 2 ms)",
        "",
        "| Benchmark | Base | Change | Result |",
        "|---|---|---|---|",
    ]
    for r in rows:
        change = (
            "new" if r.base_s is None else "removed" if r.head_s is None else f"{r.change:+.1%}"
        )
        result = "**regression**" if r.regression else "ok"
        lines.append(f"| {r.name} | {fmt(r.base_s)} → {fmt(r.head_s)} | {change} | {result} |")
    return "\n".join(lines) + "\n"
