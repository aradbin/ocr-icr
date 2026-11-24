"""Command line.

    evalharness baseline --kind oracle|null|noisy --dataset out/synth/manifest.json --out preds/
    evalharness run --dataset out/synth/manifest.json --predictions preds/ --forms forms \\
        --out reports/run1 [--split test] [--system NAME]
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from evalharness.baselines import KINDS, write_predictions
from evalharness.data import load_evaluation, load_forms
from evalharness.metrics import build_report
from evalharness.summary import render
from ocricr.core.schemas.dataset import Split


def _baseline(args: argparse.Namespace) -> int:
    count = write_predictions(args.dataset, args.kind, args.out, args.seed)
    sys.stdout.write(f"wrote {count} {args.kind} predictions to {args.out}\n")
    return 0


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
    sys.stdout.write(text)
    return 0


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
    run = sub.add_parser("run", help="evaluate predictions against ground truth")
    run.add_argument("--dataset", type=Path, required=True, help="manifest.json")
    run.add_argument("--predictions", type=Path, required=True, help="directory of <item_id>.json")
    run.add_argument("--forms", type=Path, required=True, help="directory with form.yaml files")
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--split", action="append", choices=[s.value for s in Split])
    run.add_argument("--system", help="name shown in the report (default: predictions dir name)")
    run.add_argument("--no-timestamp", action="store_true", help="reproducible output")
    run.set_defaults(handler=_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.handler(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
