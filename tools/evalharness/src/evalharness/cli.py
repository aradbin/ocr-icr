"""Command line.

    evalharness baseline --kind oracle|null|noisy --dataset out/synth/manifest.json --out preds/
    evalharness run --dataset out/synth/manifest.json --predictions preds/ --forms forms \\
        --out reports/run1 [--split test] [--system NAME]
    evalharness diff --base reports/run1/report.json --candidate reports/run2/report.json \\
        --out reports/diff   (exit code 1 if a critical field regressed)
    evalharness cards --dataset out/cards/*/manifest.json --models DIR --text-model ID@VERSION \\
        --trusted key.pub --out reports/cards
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from evalharness.baselines import KINDS, write_predictions
from evalharness.data import load_evaluation, load_form_dirs, load_forms
from evalharness.diff import diff, render_diff
from evalharness.html import render_html
from evalharness.metrics import Report, build_report
from evalharness.summary import render
from ocricr.core.schemas.dataset import Split


def _baseline(args: argparse.Namespace) -> int:
    count = write_predictions(args.dataset, args.kind, args.out, args.seed)
    sys.stdout.write(f"wrote {count} {args.kind} predictions to {args.out}\n")
    return 0


def _system(args: argparse.Namespace) -> int:
    from evalharness.systems import product, tesseract

    found = load_form_dirs(args.forms)
    forms = {k: f for k, (f, _) in found.items()}
    dirs = {k: d for k, (_, d) in found.items()}
    if args.name == "tesseract":
        count = tesseract.write_predictions(args.dataset, dirs, forms, args.out, args.limit)
    else:
        if not (args.models and args.text_model and args.trusted):
            sys.stderr.write("--name product needs --models, --text-model and --trusted\n")
            return 2
        recognizers = product.load(args.models, args.text_model, args.trusted, args.threads)
        count = product.write_predictions(
            args.dataset, dirs, forms, args.out, recognizers, args.limit
        )
    sys.stdout.write(f"wrote {count} {args.name} predictions to {args.out}\n")
    return 0


def _verify(args: argparse.Namespace) -> int:
    """Check every file of a dataset against the SHA-256 in its manifest (ADR 0008)."""
    import hashlib

    from ocricr.core.schemas.dataset import DatasetManifest

    manifest = DatasetManifest.model_validate_json(args.dataset.read_text(encoding="utf-8"))
    problems = []
    checked = 0
    for item in manifest.items:
        for ref in (*item.pages, item.ground_truth):
            path = args.dataset.parent / ref.path
            checked += 1
            if not path.is_file():
                problems.append(f"{item.item_id}: missing {ref.path}")
            elif hashlib.sha256(path.read_bytes()).hexdigest() != ref.sha256:
                problems.append(f"{item.item_id}: hash mismatch {ref.path}")
    for problem in problems:
        sys.stdout.write(problem + "\n")
    sys.stdout.write(
        f"{manifest.dataset_id} {manifest.version}: {checked} files, {len(problems)} problem(s)\n"
    )
    return 1 if problems else 0


def _run(args: argparse.Namespace) -> int:
    forms = load_forms(args.forms)
    splits = {Split(s) for s in args.split} if args.split else None
    evaluation = load_evaluation(args.dataset, args.predictions, forms, splits)
    created = None if args.no_timestamp else datetime.now(UTC)
    report = build_report(evaluation, args.system or args.predictions.name, created)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    text = render(report)
    (args.out / "summary.md").write_text(text, encoding="utf-8")
    (args.out / "report.html").write_text(render_html(report), encoding="utf-8")
    sys.stdout.write(text)
    return 0


def _cards(args: argparse.Namespace) -> int:
    from evalharness import cards

    if args.add:
        counts: Counter[tuple[cards.Row, str]] = Counter()
        for path in args.add:
            counts += cards.from_lines(path.read_text(encoding="utf-8"))
    else:
        if not (args.dataset and args.models and args.text_model and args.trusted):
            sys.stderr.write("needs --dataset, --models, --text-model and --trusted\n")
            return 2
        from evalharness.systems import product

        definitions = list(load_forms(args.cards).values())
        reader = product.load_reader(args.models, args.text_model, args.trusted, args.threads)
        today = datetime.now(UTC).date()
        counts = cards.measure(args.dataset, definitions, reader, today, args.part)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "counts.csv").write_text(cards.to_lines(counts), encoding="utf-8")
    text = cards.render_cards(counts)
    (args.out / "summary.md").write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 0


def _part(text: str) -> tuple[int, int]:
    k, n = (int(v) for v in text.split("/"))
    if not 1 <= k <= n:
        raise ValueError
    return k, n


def _diff(args: argparse.Namespace) -> int:
    base = Report.model_validate_json(args.base.read_text(encoding="utf-8"))
    candidate = Report.model_validate_json(args.candidate.read_text(encoding="utf-8"))
    result = diff(base, candidate)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "diff.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    text = render_diff(result)
    (args.out / "diff.md").write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 1 if result.regressions else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="evalharness",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    baseline = sub.add_parser("baseline", help="write predictions of a reference system")
    baseline.add_argument("--kind", choices=KINDS, required=True)
    baseline.add_argument("--dataset", type=Path, required=True, help="manifest.json")
    baseline.add_argument("--out", type=Path, required=True)
    baseline.add_argument("--seed", type=int, default=0)
    baseline.set_defaults(handler=_baseline)
    system = sub.add_parser("system", help="run the product's recognizers or a baseline")
    system.add_argument("--name", choices=["tesseract", "product"], required=True)
    system.add_argument("--dataset", type=Path, required=True, help="manifest.json")
    system.add_argument("--forms", type=Path, required=True)
    system.add_argument("--out", type=Path, required=True)
    system.add_argument("--limit", type=int, help="only the first N items")
    system.add_argument("--models", type=Path, help="product: directory of signed models")
    system.add_argument("--text-model", help="product: <model id>@<version>")
    system.add_argument("--trusted", type=Path, action="append", help="product: public key (PEM)")
    system.add_argument("--threads", type=int, default=2, help="product: CPU threads per model run")
    system.set_defaults(handler=_system)
    verify = sub.add_parser("verify", help="check a dataset's files against its manifest hashes")
    verify.add_argument("--dataset", type=Path, required=True, help="manifest.json")
    verify.set_defaults(handler=_verify)
    run = sub.add_parser("run", help="evaluate predictions against ground truth")
    run.add_argument("--dataset", type=Path, required=True, help="manifest.json")
    run.add_argument("--predictions", type=Path, required=True, help="directory of <item_id>.json")
    run.add_argument("--forms", type=Path, required=True, help="directory with form.yaml files")
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--split", action="append", choices=[s.value for s in Split])
    run.add_argument("--system", help="name shown in the report (default: predictions dir name)")
    run.add_argument("--no-timestamp", action="store_true", help="reproducible output")
    run.set_defaults(handler=_run)
    cards = sub.add_parser("cards", help="how well identity cards are read; writes only counts")
    cards.add_argument("--dataset", type=Path, nargs="+", help="manifest.json of card datasets")
    cards.add_argument("--cards", type=Path, default=Path("cards"), help="card definitions")
    cards.add_argument("--models", type=Path, help="directory of signed models")
    cards.add_argument("--text-model", help="<model id>@<version>")
    cards.add_argument("--trusted", type=Path, action="append", help="public key (PEM)")
    cards.add_argument("--threads", type=int, default=2, help="CPU threads per model run")
    cards.add_argument("--part", type=_part, default=(1, 1), help="k/n: only every n-th card")
    cards.add_argument("--add", type=Path, nargs="+", help="add up counts.csv files of parts")
    cards.add_argument("--out", type=Path, required=True)
    cards.set_defaults(handler=_cards)
    compare = sub.add_parser("diff", help="compare two reports; exit 1 on a critical regression")
    compare.add_argument(
        "--base", type=Path, required=True, help="report.json of the current system"
    )
    compare.add_argument("--candidate", type=Path, required=True, help="report.json to compare")
    compare.add_argument("--out", type=Path, required=True)
    compare.set_defaults(handler=_diff)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.handler(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
