"""End to end on synthetic data: export → three annotators over HTTP → agreement → adjudication →
ground truth that matches the generator's truth."""

import json
import shutil
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from evalharness.baselines import write_predictions
from evalharness.data import load_evaluation, load_form_dirs, load_forms
from evalharness.imaging import page_view
from evalharness.metrics import build_report
from labeling.cli import main
from labeling.export import export_bundle, task_picture, task_region
from labeling.labels import (
    UnresolvedLabelsError,
    agreement_report,
    agrees,
    build_dataset,
    disputed_tasks,
    final_labels,
    read_events,
)
from labeling.models import Bundle, CollectedItem, LabelEvent, Marker
from labeling.server import Session, serve
from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.result import DocumentResult
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_dataset
from synthgen.scan import PROFILES
from synthgen.template import load_bundle

DEMO = REPO_ROOT / "forms" / "demo-aof"
ANNOTATORS = ["a01", "a02", "a03"]
AT = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("synth")
    config = load_config(DEMO / "synth.yaml").model_copy(
        update={"edge_cases": EdgeCaseRates.none()}
    )
    generate_dataset(
        load_bundle(DEMO),
        config,
        count=3,
        seed=12,
        writer_count=4,
        out=out,
        command="t",
        profile=PROFILES["clean"],
    )
    return out / "manifest.json"


def truth_values(manifest: Path) -> dict[tuple[str, str], Any]:
    data = DatasetManifest.model_validate_json(manifest.read_text("utf-8"))
    out = {}
    for item in data.items:
        truth = DocumentResult.model_validate_json(
            (manifest.parent / item.ground_truth.path).read_text("utf-8")
        )
        for f in truth.fields:
            assert f.final is not None
            out[(item.item_id, f.name)] = f.final.value
    return out


class Client:
    def __init__(self, bundle: Path, annotator: str, adjudicate: bool = False) -> None:
        self.server = serve(Session(bundle, annotator, adjudicate), 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def get(self, path: str, host: str | None = None) -> tuple[int, bytes]:
        request = urllib.request.Request(self.base + path)
        if host:
            request.add_header("Host", host)
        try:
            with urllib.request.urlopen(request) as response:  # local test server
                return response.status, response.read()
        except urllib.error.HTTPError as err:
            return err.code, err.read()

    def post(self, body: dict[str, Any], header: bool = True) -> tuple[int, dict[str, Any]]:
        request = urllib.request.Request(
            self.base + "/api/label",
            data=json.dumps(body).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        if header:
            request.add_header("X-Labeling", "1")
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def bundle(synthetic: Path, tmp_path: Path) -> Path:
    out = tmp_path / "bundle"
    export_bundle(
        synthetic, load_form_dirs(REPO_ROOT / "forms"), ANNOTATORS, out, double_rate=0.5, seed=3
    )
    return out


def test_export_writes_crops_and_assignments(bundle: Path) -> None:
    data = Bundle.model_validate_json((bundle / "bundle.json").read_text("utf-8"))
    assert len(data.tasks) == 3 * 34
    test_items = {i.item_id for i in data.items if i.split.value == "test"}
    for task in data.tasks:
        assert (bundle / task.crop).is_file()
        assert len(set(task.assigned_to)) == len(task.assigned_to)
        if task.item_id in test_items:
            assert len(task.assigned_to) == 2  # golden test split: always double-annotated
    assert any(len(t.assigned_to) == 2 for t in data.tasks if t.item_id not in test_items)
    radio = next(t for t in data.tasks if t.field == "account_type")
    assert [o.value for o in radio.options] == ["savings", "current", "snd"]


def test_server_security(bundle: Path) -> None:
    client = Client(bundle, "a01")
    try:
        assert client.get("/")[0] == 200
        assert client.get("/", host="evil.example:80")[0] == 403  # DNS rebinding
        nxt = json.loads(client.get("/api/next")[1])
        task_id = nxt["task"]["task_id"]
        assert "assigned_to" not in nxt["task"]
        assert client.post({"task_id": task_id, "value": "x"}, header=False)[0] == 403  # cross-site
        other = next(
            t
            for t in Bundle.model_validate_json((bundle / "bundle.json").read_text("utf-8")).tasks
            if "a01" not in t.assigned_to
        )
        assert client.post({"task_id": other.task_id, "value": "x"})[0] == 403
        assert client.get(f"/crop/{other.task_id}")[0] == 404
        assert client.post({"task_id": task_id, "markers": ["nonsense"]})[0] == 400
        status, png = client.get(f"/crop/{task_id}")
        assert status == 200
        assert png.startswith(b"\x89PNG")
        audit = (bundle / "audit" / "a01.jsonl").read_text("utf-8").splitlines()
        assert json.loads(audit[-1]) == {
            **json.loads(audit[-1]),
            "event": "view",
            "task_id": task_id,
        }
    finally:
        client.close()


def test_full_labeling_cycle(synthetic: Path, bundle: Path) -> None:
    truth = truth_values(synthetic)
    data = Bundle.model_validate_json((bundle / "bundle.json").read_text("utf-8"))
    tasks = {t.task_id: t for t in data.tasks}
    planted_disputes = 0
    for annotator in ANNOTATORS:
        client = Client(bundle, annotator)
        try:
            payload = json.loads(client.get("/api/next")[1])
            while payload["task"]:
                task = tasks[payload["task"]["task_id"]]
                value = truth[(task.item_id, task.field)]
                # a03 mistypes boxed text on double-annotated tasks: disputes to adjudicate
                if (
                    annotator == "a03"
                    and len(task.assigned_to) == 2
                    and isinstance(value, str)
                    and value
                ):
                    value = value[:-1] + ("0" if value[-1] != "0" else "1")
                    planted_disputes += 1
                status, payload = client.post(
                    {"task_id": task.task_id, "value": value, "duration_ms": 900}
                )
                assert status == 200
        finally:
            client.close()
    assert planted_disputes > 0
    events = read_events(bundle / "labels")
    with pytest.raises(UnresolvedLabelsError, match="dispute"):
        final_labels(data, events)
    assert main(["agreement", "--bundle", str(bundle)]) == 0
    report = json.loads((bundle / "agreement.json").read_text("utf-8"))
    assert report["open_disputes"] == planted_disputes
    assert any(r["exact_agreement"] < 1 for r in report["by_field_type"].values())
    # A senior verifier resolves every dispute in adjudication mode.
    judge = Client(bundle, "s01", adjudicate=True)
    try:
        payload = json.loads(judge.get("/api/next")[1])
        resolved = 0
        while payload["task"]:
            assert len(payload["answers"]) == 2
            task = tasks[payload["task"]["task_id"]]
            status, payload = judge.post(
                {"task_id": task.task_id, "value": truth[(task.item_id, task.field)]}
            )
            assert status == 200
            resolved += 1
        assert resolved == planted_disputes
    finally:
        judge.close()
    out = bundle.parent / "golden"
    assert (
        main(
            [
                "build",
                "--bundle",
                str(bundle),
                "--out",
                str(out),
                "--dataset-id",
                "golden",
                "--version",
                "1.0.0",
            ]
        )
        == 0
    )
    assert truth_values(out / "manifest.json") == truth  # the labels reproduce the truth exactly
    # And the harness scores the generator's own truth as 100% against the labeled set.
    preds = bundle.parent / "preds"
    write_predictions(synthetic, "oracle", preds)
    result = build_report(
        load_evaluation(out / "manifest.json", preds, load_forms(REPO_ROOT / "forms")), "o"
    )
    assert result.summary.accuracy.value == 1.0


def test_illegible_fields_are_excluded_from_scoring(synthetic: Path, bundle: Path) -> None:
    data = Bundle.model_validate_json((bundle / "bundle.json").read_text("utf-8"))
    truth = truth_values(synthetic)
    events = []
    for i, task in enumerate(data.tasks):
        for annotator in task.assigned_to:
            markers = (Marker.ILLEGIBLE,) if i == 0 else ()
            events.append(
                LabelEvent(
                    task_id=task.task_id,
                    annotator=annotator,
                    value=truth[(task.item_id, task.field)],
                    markers=markers,
                    at=AT,
                    duration_ms=1,
                    guide_version="1.0.0",
                )
            )
    out = bundle.parent / "golden2"
    build_dataset(data, events, bundle, out, "g", "1.0.0")
    preds = bundle.parent / "preds2"
    write_predictions(synthetic, "oracle", preds)
    evaluation = load_evaluation(out / "manifest.json", preds, load_forms(REPO_ROOT / "forms"))
    assert evaluation.excluded_fields == 1
    assert any("excluded" in w for w in build_report(evaluation, "o").warnings)


def test_agreement_ignores_spacing_and_notes() -> None:
    def event(value: str | bool | None, *markers: Marker) -> LabelEvent:
        return LabelEvent(
            task_id="t1",
            annotator="a01",
            value=value,
            markers=markers,
            at=AT,
            duration_ms=0,
            guide_version="1.0.0",
        )

    assert agrees(event("MD  RAHIM"), event("MD RAHIM", Marker.UNCERTAIN))
    assert not agrees(event("MD RAHIM"), event("MD RAHIM", Marker.ILLEGIBLE))
    assert not agrees(event(True), event(False))


def test_cli_export_rejects_names_as_ids(synthetic: Path, tmp_path: Path) -> None:
    assert (
        main(
            [
                "export",
                "--dataset",
                str(synthetic),
                "--forms",
                str(REPO_ROOT / "forms"),
                "--annotators",
                "Rahim,Karim",
                "--out",
                str(tmp_path / "b"),
            ]
        )
        == 2
    )
    assert (
        main(
            [
                "export",
                "--dataset",
                str(synthetic),
                "--forms",
                str(REPO_ROOT / "forms"),
                "--annotators",
                "a01,a02",
                "--out",
                str(tmp_path / "b"),
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "build",
                "--bundle",
                str(tmp_path / "b"),
                "--out",
                str(tmp_path / "o"),
                "--dataset-id",
                "g",
                "--version",
                "1.0.0",
            ]
        )
        == 1
    )  # nothing labeled yet


@pytest.fixture(scope="module")
def collected_bundle(synthetic: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The synthetic forms as if from our own collection. The sheets asked for the truth, except
    that every sheet's occupation differs from what was written."""
    truth = truth_values(synthetic)
    items: dict[str, dict[str, Any]] = {}
    for (item, field), value in truth.items():
        items.setdefault(item, {})[field] = "Astronaut" if field == "occupation" else value
    sheets = {
        item: CollectedItem(
            writer_role="customer", batch_id="b1", scanner={"dpi": 300}, expected=expected
        ).model_dump(mode="json")
        for item, expected in items.items()
    }
    path = synthetic.parent / "collected.json"
    path.write_text(json.dumps(sheets), "utf-8")
    out = tmp_path_factory.mktemp("collected") / "bundle"
    try:
        export_bundle(
            synthetic, load_form_dirs(REPO_ROOT / "forms"), ANNOTATORS, out, double_rate=0.5, seed=3
        )
    finally:
        path.unlink()
    return out


@pytest.fixture
def collected(collected_bundle: Path, tmp_path: Path) -> Path:
    """A copy, because the tests write labels into it."""
    return shutil.copytree(collected_bundle, tmp_path / "collected")


def test_only_the_first_annotator_sees_the_sheet_value(collected: Path) -> None:
    data = Bundle.model_validate_json((collected / "bundle.json").read_text("utf-8"))
    tasks = {t.task_id: t for t in data.tasks}
    seen, blind = 0, 0
    for annotator in ANNOTATORS:
        client = Client(collected, annotator)
        try:
            payload = json.loads(client.get("/api/next")[1])
            while payload["task"]:
                task = tasks[payload["task"]["task_id"]]
                assert "has_expected" not in payload["task"]
                if task.assigned_to[0] == annotator:
                    seen += 1
                    assert payload["expected"] == {"value": data.expected(task)}
                else:
                    blind += 1
                    assert "expected" not in payload
                _, payload = client.post({"task_id": task.task_id, "value": None})
        finally:
            client.close()
    assert seen == len(data.tasks)
    assert blind > 0
    for event in read_events(collected / "labels"):
        assert event.expected_shown == (tasks[event.task_id].assigned_to[0] == event.annotator)


def _answers(data: Bundle, value: Any) -> list[LabelEvent]:
    return [
        LabelEvent(
            task_id=t.task_id,
            annotator=a,
            value=value(t),
            at=AT,
            duration_ms=1,
            guide_version="1.1.0",
        )
        for t in data.tasks
        for a in t.assigned_to
    ]


def test_agreeing_against_the_sheet_needs_adjudication(synthetic: Path, collected: Path) -> None:
    data = Bundle.model_validate_json((collected / "bundle.json").read_text("utf-8"))
    truth = truth_values(synthetic)

    def in_capitals(task: Any) -> Any:
        value = truth[(task.item_id, task.field)]
        return value.upper() if isinstance(value, str) and task.field_type == "text_line" else value

    events = _answers(data, in_capitals)
    double = {t.task_id for t in data.tasks if t.field == "occupation" and len(t.assigned_to) == 2}
    assert double
    assert set(disputed_tasks(data, events)) == double  # capitals alone are no difference
    with pytest.raises(UnresolvedLabelsError, match=f"{len(double)} dispute"):
        final_labels(data, events)
    judge_sees: Any = {}
    (collected / "labels").mkdir()
    (collected / "labels" / "x.jsonl").write_text(
        "\n".join(e.model_dump_json() for e in events), "utf-8"
    )
    judge = Client(collected, "s01", adjudicate=True)
    try:
        judge_sees = json.loads(judge.get("/api/next")[1])
    finally:
        judge.close()
    assert judge_sees["expected"] == {"value": "Astronaut"}
    assert len(judge_sees["answers"]) == 2

    # A single annotator's correction stands, and the report counts it.
    report: Any = agreement_report(data, events)["instruction_sheets"]
    single = sum(t.field == "occupation" and len(t.assigned_to) == 1 for t in data.tasks)
    assert report["by_field_type"]["text_line"]["differed"] == single
    assert report["items_to_check"] == []


def test_a_form_that_differs_everywhere_was_probably_paired_wrongly(collected: Path) -> None:
    data = Bundle.model_validate_json((collected / "bundle.json").read_text("utf-8"))
    wrong = next(i.item_id for i in data.items if i.split.value != "test")

    def value(task: Any) -> Any:
        expected = data.expected(task)
        return f"not {expected}" if task.item_id == wrong else expected

    report: Any = agreement_report(data, _answers(data, value))["instruction_sheets"]
    assert report["items_to_check"] == [wrong]


def test_annotators_see_corrections_above_a_box_but_no_other_field(
    synthetic: Path, tmp_path: Path
) -> None:
    form = load_bundle(DEMO).form
    income = next(f for f in form.fields if f.name == "monthly_income")
    region = task_region(income, form.fields)
    assert region.y == pytest.approx(income.region.y - 6.0)  # up to the field above
    out = tmp_path / "bundle"
    bundle = export_bundle(synthetic, load_form_dirs(REPO_ROOT / "forms"), ANNOTATORS, out)
    task = next(t for t in bundle.tasks if t.field == "monthly_income")
    with Image.open(out / task.crop) as crop:
        assert crop.width / crop.height == pytest.approx(region.width / region.height, rel=0.03)


def test_a_skewed_scan_does_not_show_the_field_above() -> None:
    """Crops aren't straightened: without masking, the corner of a wide field's crop would reach
    into the field above on a tilted page."""
    form = load_bundle(DEMO).form
    template = Image.open(DEMO / "template" / "page-1.png").convert("L")
    address = next(f for f in form.fields if f.name == "permanent_address")
    above = next(f for f in form.fields if f.name == "present_address").region
    px = 300 / 25.4
    filled = template.copy()
    left, top = round((above.x + 1) * px), round((above.y + 1) * px)
    right, bottom = round((above.right - 1) * px), round((above.bottom - 1) * px)
    filled.paste(0, (left, top, right, bottom))
    dark = []
    for page in (template, filled):
        scan = page.rotate(1.0, resample=Image.Resampling.BICUBIC, fillcolor=255)
        scan.info["dpi"] = (300, 300)
        view = page_view(scan, template, form.page(1))
        assert view.affine is not None
        dark.append(int((np.asarray(task_picture(view, address, form.fields)) < 128).sum()))
    assert dark[1] <= dark[0] * 1.02
