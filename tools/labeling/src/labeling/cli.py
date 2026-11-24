"""Command line.

    labeling export --dataset <manifest.json|scans.json> --forms forms --annotators a01,a02,a03 \\
        --out bundle/ [--double-rate 0.1] [--provenance real-controlled]
    labeling serve --bundle bundle/ --annotator a01 [--port 8765] [--adjudicate]
    labeling agreement --bundle bundle/            (writes bundle/agreement.json)
    labeling build --bundle bundle/ --out dataset/ --dataset-id golden --version 1.0.0
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from evalharness.data import load_form_dirs
from labeling.export import export_bundle
from labeling.labels import (
    UnresolvedLabelsError,
    agreement_report,
    build_dataset,
    disputed_tasks,
    read_events,
)
from labeling.models import Bundle
from labeling.server import Session, serve

_ID = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}$")


def _bundle(path: Path) -> Bundle:
    return Bundle.model_validate_json((path / "bundle.json").read_text(encoding="utf-8"))


def _export(args: argparse.Namespace) -> int:
    annotators = [a.strip() for a in args.annotators.split(",") if a.strip()]
    if not all(_ID.fullmatch(a) for a in annotators):
        sys.stderr.write("annotator ids must be opaque ids like a01 (never names)\n")
        return 2
    bundle = export_bundle(
        args.dataset,
        load_form_dirs(args.forms),
        annotators,
        args.out,
        double_rate=args.double_rate,
        seed=args.seed,
        provenance=args.provenance,
        bundle_id=args.bundle_id,
    )
    double = sum(len(t.assigned_to) > 1 for t in bundle.tasks)
    sys.stdout.write(
        f"{len(bundle.tasks)} tasks from {len(bundle.items)} items "
        f"({double} double-annotated) in {args.out}\n"
    )
    return 0


def _serve(args: argparse.Namespace) -> int:
    session = Session(args.bundle, args.annotator, args.adjudicate)
    server = serve(session, args.port)
    port = server.server_address[1]
    sys.stdout.write(
        f"{len(session.tasks)} task(s) for {args.annotator}: http://127.0.0.1:{port}/\n"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:  # pragma: no cover
        pass
    finally:
        server.server_close()
    return 0


def _labels(bundle_dir: Path) -> list:  # type: ignore[type-arg]
    labels_dir = bundle_dir / "labels"
    return read_events(labels_dir) if labels_dir.is_dir() else []


def _agreement(args: argparse.Namespace) -> int:
    bundle = _bundle(args.bundle)
    events = _labels(args.bundle)
    report = agreement_report(bundle, events)
    report["open_disputes"] = len(disputed_tasks(bundle, events))
    (args.bundle / "agreement.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 0


def _build(args: argparse.Namespace) -> int:
    try:
        manifest = build_dataset(
            _bundle(args.bundle),
            _labels(args.bundle),
            args.bundle,
            args.out,
            args.dataset_id,
            args.version,
        )
    except UnresolvedLabelsError as exc:
        sys.stderr.write(f"cannot build yet: {exc}\n")
        return 1
    sys.stdout.write(f"wrote {len(manifest.items)} items to {args.out}\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="labeling", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    e = sub.add_parser("export", help="export field-crop tasks")
    e.add_argument("--dataset", type=Path, required=True)
    e.add_argument("--forms", type=Path, required=True)
    e.add_argument("--annotators", required=True, help="comma-separated opaque ids, e.g. a01,a02")
    e.add_argument("--out", type=Path, required=True)
    e.add_argument("--double-rate", type=float, default=0.1)
    e.add_argument("--seed", type=int, default=0)
    e.add_argument("--provenance", choices=["synthetic", "real-controlled"], default="synthetic")
    e.add_argument("--bundle-id", default="bundle")
    e.set_defaults(handler=_export)
    s = sub.add_parser("serve", help="open the transcription page for one annotator")
    s.add_argument("--bundle", type=Path, required=True)
    s.add_argument("--annotator", required=True)
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--adjudicate", action="store_true", help="resolve disagreements")
    s.set_defaults(handler=_serve)
    a = sub.add_parser("agreement", help="inter-annotator agreement report")
    a.add_argument("--bundle", type=Path, required=True)
    a.set_defaults(handler=_agreement)
    b = sub.add_parser("build", help="build ground truth and a dataset manifest")
    b.add_argument("--bundle", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--dataset-id", required=True)
    b.add_argument("--version", required=True)
    b.set_defaults(handler=_build)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.handler(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
