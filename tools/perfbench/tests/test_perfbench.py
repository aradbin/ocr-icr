from pathlib import Path

import numpy as np
import pytest

from ocricr.pipeline.catalog import load_catalog_form
from ocricr.recognition.api import default_recognizers
from perfbench import stages
from perfbench.cli import main
from perfbench.core import Benchmark, PerfReport, Registry, Timing, compare, render_comparison, run
from perfbench.suite import DEMO, _aof, build


def report(**medians: float) -> PerfReport:
    return PerfReport(
        python="3.13",
        machine="x",
        peak_rss_mb=1.0,
        benchmarks={k: Timing(repeats=3, median_s=v, p95_s=v, min_s=v) for k, v in medians.items()},
    )


def test_regression_needs_relative_and_absolute_slowdown() -> None:
    rows = {
        r.name: r
        for r in compare(
            [report(a=0.100, b=0.0010, c=0.100)], [report(a=0.115, b=0.0015, c=0.105, d=0.1)]
        )
    }
    assert rows["a"].regression  # +15% and +15 ms
    assert not rows["b"].regression  # +50% but only 0.5 ms: noise
    assert not rows["c"].regression  # +5%
    assert rows["d"].base_s is None
    assert not rows["d"].regression


def test_best_of_several_runs_absorbs_interference() -> None:
    rows = compare([report(a=0.100), report(a=0.140)], [report(a=0.150), report(a=0.105)])
    assert not rows[0].regression  # best 0.100 vs best 0.105


def test_render_marks_regressions() -> None:
    text = render_comparison(compare([report(a=0.1)], [report(a=0.2)]), 0.1)
    assert "**regression**" in text
    assert "+100.0%" in text


def test_runner_measures_registered_benchmarks() -> None:
    calls: list[int] = []
    registry = Registry()
    registry.add(Benchmark("x.fast", lambda: 5, lambda s: calls.append(s), repeats=4, warmup=2))
    result = run(registry)
    assert calls == [5] * 6
    assert result.benchmarks["x.fast"].repeats == 4
    assert result.peak_rss_mb > 0
    with pytest.raises(ValueError, match="duplicate"):
        registry.add(Benchmark("x.fast", lambda: 0, lambda s: None))
    assert run(registry, only="nothing").benchmarks == {}


def test_suite_registers_phase0_benchmarks() -> None:
    names = set(build().benchmarks)
    assert {
        "schema.parse_result_x20",
        "core.log_1000_safe_events",
        "evalharness.report_200_documents",
    } <= names


def test_cli_run_and_compare(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "head.json"
    assert main(["run", "--out", str(out), "--only", "parse_result"]) == 0
    assert "schema.parse_result_x20" in capsys.readouterr().out
    slow = tmp_path / "slow.json"
    slow.write_text(report(**{"schema.parse_result_x20": 10.0}).model_dump_json(), "utf-8")
    summary = tmp_path / "summary.md"
    assert main(["compare", "--base", str(out), "--head", str(out), "--summary", str(summary)]) == 0
    assert main(["compare", "--base", str(out), "--head", str(slow)]) == 1
    assert summary.read_text("utf-8").startswith("## Performance")


STAGES = {
    "pipeline.decode_aof",
    "pipeline.qa_page",
    "pipeline.preprocess_page",
    "pipeline.identify_page",
    "pipeline.register_page",
    "pipeline.crop_page",
    "pipeline.aof_machine_time",
}


def test_suite_registers_one_benchmark_per_stage_and_the_aof_machine_time() -> None:
    assert set(build().benchmarks) >= STAGES


def test_the_stage_benchmarks_time_the_success_path_of_every_stage() -> None:
    """A page that fell out of a stage (rejected, unidentified, not registered) would time the
    wrong path: the stages raise instead. The machine time covers every field of the form."""
    data, form, pages = _aof()
    assert [page.template.page for _, _, page in pages] == [1, 2]
    fields = stages.machine_time(data, load_catalog_form(DEMO / "form.yaml"), default_recognizers())
    assert fields == len(form.definition.fields)
    assert stages.crop_page(pages[0][2], default_recognizers()) > 0


def test_a_page_off_the_success_path_fails_the_benchmark() -> None:
    _, form, pages = _aof()
    _, skew, page = pages[0]
    with pytest.raises(stages.StageError):
        stages.identify_page(np.full_like(page.normalized, 255), skew, form)
