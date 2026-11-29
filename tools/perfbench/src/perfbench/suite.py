"""The benchmark suite: Phase 0's, and one benchmark per pipeline stage (``perfbench.stages``)."""

from __future__ import annotations

import io
import logging
import tempfile
from functools import cache
from pathlib import Path
from typing import Any

from evalharness.baselines import write_predictions
from evalharness.data import load_evaluation, load_forms
from evalharness.metrics import build_report
from ocricr.core.ids import DocumentId
from ocricr.core.log import configure_logging, get_logger, is_strict, set_strict
from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.formdef import load_form_definition
from ocricr.core.schemas.result import DocumentResult
from ocricr.ingestion.decoding import DecodedPage
from ocricr.pipeline.catalog import CatalogForm, load_catalog_form
from ocricr.recognition.api import default_recognizers
from perfbench import stages
from perfbench.core import Benchmark, Registry
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_dataset, generate_item
from synthgen.scan import PROFILES
from synthgen.template import load_bundle, render_page
from synthgen.writers import make_writer

DEMO = REPO_ROOT / "forms" / "demo-aof"
_WORK = Path(tempfile.mkdtemp(prefix="perfbench-"))


def _dataset() -> Path:
    """Three synthetic documents, generated once and shared by the benchmarks that need them."""
    out = _WORK / "data"
    if not (out / "manifest.json").exists():
        config = load_config(DEMO / "synth.yaml").model_copy(
            update={"edge_cases": EdgeCaseRates.none()}
        )
        generate_dataset(
            load_bundle(DEMO), config, count=3, seed=1, writer_count=4, out=out, command="perfbench"
        )
    return out / "manifest.json"


def _truth_json() -> str:
    manifest = DatasetManifest.model_validate_json(_dataset().read_text("utf-8"))
    return (_dataset().parent / manifest.items[0].ground_truth.path).read_text("utf-8")


def _parse_results(text: str) -> None:
    for _ in range(20):
        DocumentResult.model_validate_json(text)


def _logging_setup() -> Any:
    stream = io.StringIO()
    previous = is_strict()
    configure_logging(level="INFO", strict=False, stream=stream)
    set_strict(previous)
    return get_logger("perfbench"), DocumentId.new()


def _log_1000(state: Any) -> None:
    log, doc = state
    for i in range(1000):
        log.info("bench.event", document_id=doc, index=i, ratio=0.5)
    for handler in logging.getLogger().handlers:
        stream = getattr(handler, "stream", None)
        if isinstance(stream, io.StringIO):
            stream.seek(0)
            stream.truncate()


def _evaluation_setup() -> tuple[Path, Path, Any]:
    manifest_path = _dataset()
    base = DatasetManifest.model_validate_json(manifest_path.read_text("utf-8"))
    items = []
    for i in range(200):  # 200 documents sharing three truth files
        src = base.items[i % len(base.items)]
        items.append(src.model_copy(update={"item_id": f"b{i:05d}", "group_key": src.group_key}))
    big = base.model_copy(update={"items": tuple(items)})
    path = _WORK / "big" / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    for item in base.items:
        target = path.parent / item.ground_truth.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            (manifest_path.parent / item.ground_truth.path).read_text("utf-8"), "utf-8"
        )
    path.write_text(big.model_dump_json(), "utf-8")
    preds = path.parent / "preds"
    write_predictions(path, "noisy", preds)
    return path, preds, load_forms(REPO_ROOT / "forms")


type Prepared = tuple[DecodedPage, float, stages.Page]


@cache
def _aof() -> tuple[bytes, CatalogForm, tuple[Prepared, ...]]:
    """One synthetic AOF (both pages) through every stage once, untimed, so each stage benchmark
    starts from its stage's real input."""
    manifest = DatasetManifest.model_validate_json(_dataset().read_text("utf-8"))
    scans = [_dataset().parent / page.path for page in manifest.items[0].pages]
    data = stages.upload_bytes(scans)
    form = load_catalog_form(DEMO / "form.yaml")
    pages = []
    for decoded in stages.decode_all(data):
        skew, page, _ = stages.through_registration(decoded, form)
        pages.append((decoded, skew, page))
    return data, form, tuple(pages)


def _first() -> Prepared:
    """Page 1 of the AOF, the denser page, for the per-page stages."""
    return _aof()[2][0]


def _register(state: tuple[Prepared, CatalogForm]) -> object:
    (_, skew, page), form = state
    page_def = next(p for p in form.definition.pages if p.number == page.template.page)
    return stages.register_page(page.normalized, skew, page.template, page_def)


def _stage_benchmarks(registry: Registry) -> None:
    recognizers = default_recognizers()
    registry.add(Benchmark("pipeline.decode_aof", lambda: _aof()[0], stages.decode_all, repeats=5))
    registry.add(Benchmark("pipeline.qa_page", lambda: _first()[0], stages.qa, repeats=5))
    registry.add(
        Benchmark(
            "pipeline.preprocess_page",
            lambda: _first()[2].original,
            lambda gray: stages.preprocess(gray, stages.DPI),
            repeats=5,
        )
    )
    registry.add(
        Benchmark(
            "pipeline.identify_page",
            lambda: (_first(), _aof()[1]),
            lambda s: stages.identify_page(s[0][2].normalized, s[0][1], s[1]),
            repeats=5,
        )
    )
    registry.add(
        Benchmark("pipeline.register_page", lambda: (_first(), _aof()[1]), _register, repeats=3)
    )
    registry.add(
        Benchmark(
            "pipeline.crop_page",
            lambda: _first()[2],
            lambda page: stages.crop_page(page, recognizers),
            repeats=5,
        )
    )
    registry.add(
        Benchmark(
            "pipeline.aof_machine_time",
            lambda: (_aof()[0], _aof()[1]),
            lambda s: stages.machine_time(s[0], s[1], recognizers),
            repeats=3,
        )
    )


def build() -> Registry:
    registry = Registry()
    bundle = load_bundle(DEMO)
    registry.add(Benchmark("schema.parse_result_x20", _truth_json, _parse_results, repeats=20))
    registry.add(
        Benchmark(
            "schema.load_form_definition",
            lambda: DEMO / "form.yaml",
            load_form_definition,
            repeats=20,
        )
    )
    registry.add(Benchmark("core.log_1000_safe_events", _logging_setup, _log_1000, repeats=10))
    registry.add(
        Benchmark(
            "synthgen.render_template_page", lambda: bundle, lambda b: render_page(b, 1), repeats=10
        )
    )
    registry.add(
        Benchmark(
            "synthgen.generate_item_clean",
            lambda: (bundle, load_config(DEMO / "synth.yaml"), make_writer(0, 1)),
            lambda s: generate_item(s[0], s[1], 0, 1, s[2], PROFILES["clean"]),
            repeats=3,
        )
    )
    registry.add(
        Benchmark(
            "evalharness.report_200_documents",
            _evaluation_setup,
            lambda s: build_report(load_evaluation(s[0], s[1], s[2]), "bench"),
            repeats=3,
        )
    )
    _stage_benchmarks(registry)
    return registry
