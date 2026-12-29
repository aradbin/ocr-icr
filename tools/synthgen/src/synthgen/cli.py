"""Command line.

synthgen template --form forms/demo-aof
synthgen generate --form forms/demo-aof --count 100 --seed 42 --writers 20 --out out/synth
    [--profile none|clean|typical|harsh] [--no-edge-cases]
synthgen sheets --form forms/demo-aof --batch w0a --writers 10 --per-writer 5 --out out/sheets
    [--fields list.yaml instead of --form] [--role customer|officer] [--first-writer 1]
synthgen specimens --out out/specimens
synthgen cards --card cards/nid-smart --count 20 --seed 1 --out out/cards [--copy scan|photocopy]
synthgen simulate --form forms/demo-aof --sheets out/sheets/sheets.json --batch s1 --out out/scans
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from synthgen.cards import generate_cards, load_card
from synthgen.config import EdgeCaseRates, SheetCaseRates, load_config
from synthgen.generate import generate_dataset
from synthgen.scan import PROFILES
from synthgen.sheets import (
    SheetSet,
    generate_sheets,
    source_from_form,
    source_from_list,
)
from synthgen.simulate import simulate_batch
from synthgen.specimens import PHOTO_MM, write_specimens
from synthgen.template import (
    load_bundle,
    update_template_hashes,
    write_provenance,
    write_templates,
)


def _template(args: argparse.Namespace) -> int:
    root: Path = args.form
    bundle = load_bundle(root)
    hashes = write_templates(bundle)
    update_template_hashes(bundle.form_path, hashes)
    load_bundle(root)  # the updated Form Definition must still validate
    write_provenance(root, hashes, f"synthgen template --form {root.as_posix()}")
    for path, digest in sorted(hashes.items()):
        sys.stdout.write(f"{digest}  {path}\n")
    return 0


def _generate(args: argparse.Namespace) -> int:
    root: Path = args.form
    bundle = load_bundle(root)
    config = load_config(root / "synth.yaml")
    if args.no_edge_cases:
        config = config.model_copy(update={"edge_cases": EdgeCaseRates.none()})
    command = (
        f"synthgen generate --form {root.as_posix()} --count {args.count} --seed {args.seed} "
        f"--writers {args.writers} --profile {args.profile}"
        + (" --no-edge-cases" if args.no_edge_cases else "")
    )
    manifest = generate_dataset(
        bundle,
        config,
        count=args.count,
        seed=args.seed,
        writer_count=args.writers,
        out=args.out,
        command=command,
        dataset_id=args.dataset_id,
        profile=PROFILES[args.profile],
    )
    counts = ", ".join(f"{s.value}={n}" for s, n in manifest.split_counts().items())
    sys.stdout.write(f"wrote {len(manifest.items)} items to {args.out} ({counts})\n")
    return 0


def _sheets(args: argparse.Namespace) -> int:
    path: Path = args.form or args.fields
    source = source_from_form(path) if args.form else source_from_list(path)
    if args.no_edge_cases:
        config = source.config.model_copy(update={"sheet_cases": SheetCaseRates.none()})
        source = replace(source, config=config)
    writers = [f"w{n:04d}" for n in range(args.first_writer, args.first_writer + args.writers)]
    command = (
        f"synthgen sheets {'--form' if args.form else '--fields'} {path.as_posix()} "
        f"--batch {args.batch} --seed {args.seed} --role {args.role} "
        f"--first-writer {args.first_writer} --writers {args.writers} "
        f"--per-writer {args.per_writer}" + (" --no-edge-cases" if args.no_edge_cases else "")
    )
    try:
        result = generate_sheets(
            source,
            batch=args.batch,
            seed=args.seed,
            writers=writers,
            writer_role=args.role,
            per_writer=args.per_writer,
            out=args.out,
            command=command,
        )
    except FileExistsError:
        sys.stderr.write("--out is not empty: printed sheets are never overwritten\n")
        return 2
    sys.stdout.write(f"wrote {len(result.sheets)} sheets for {len(writers)} writers\n")
    return 0


def _cards(args: argparse.Namespace) -> int:
    command = (
        f"synthgen cards --card {args.card.as_posix()} --count {args.count} --seed {args.seed} "
        f"--profile {args.profile} --copy {args.copy} --shift {args.shift}"
    )
    manifest = generate_cards(
        load_card(args.card),
        count=args.count,
        seed=args.seed,
        out=args.out,
        command=command,
        profile=PROFILES[args.profile],
        copy=args.copy,
        shift_mm=args.shift,
    )
    sys.stdout.write(f"wrote {len(manifest.items)} cards to {args.out}\n")
    return 0


def _specimens(args: argparse.Namespace) -> int:
    write_specimens(args.out, (args.photo_width, args.photo_height))
    sys.stdout.write(f"wrote photos.pdf and attachment.pdf to {args.out}\n")
    return 0


def _simulate(args: argparse.Namespace) -> int:
    sheets = SheetSet.model_validate_json(args.sheets.read_text(encoding="utf-8"))
    path = simulate_batch(
        args.form,
        sheets,
        args.out,
        batch_id=args.batch,
        seed=args.seed,
        profile=PROFILES[args.profile],
        mistake_rate=args.mistake_rate,
    )
    sys.stdout.write(f"wrote simulated scans of {len(sheets.sheets)} forms; batch file {path}\n")
    return 0


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="synthgen", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    template = sub.add_parser("template", help="render blank template pages and printable PDF")
    template.add_argument("--form", type=Path, required=True, help="form directory")
    template.set_defaults(handler=_template)
    generate = sub.add_parser("generate", help="generate filled forms with ground truth")
    generate.add_argument("--form", type=Path, required=True, help="form directory")
    generate.add_argument("--count", type=int, required=True)
    generate.add_argument("--seed", type=int, default=0)
    generate.add_argument("--writers", type=int, default=20)
    generate.add_argument("--out", type=Path, required=True)
    generate.add_argument("--dataset-id", default="synthetic")
    generate.add_argument(
        "--profile", choices=sorted(PROFILES), default="typical", help="scanner simulation"
    )
    generate.add_argument(
        "--no-edge-cases", action="store_true", help="disable injected form problems"
    )
    generate.set_defaults(handler=_generate)
    sheets = sub.add_parser("sheets", help="instruction sheets for the handwriting collection")
    source = sheets.add_mutually_exclusive_group(required=True)
    source.add_argument("--form", type=Path, help="form directory")
    source.add_argument("--fields", type=Path, help="plain field list, for a form without one")
    sheets.add_argument("--batch", required=True, help="print run id, e.g. w0a; part of every id")
    sheets.add_argument("--writers", type=_positive, required=True, help="number of writers")
    sheets.add_argument("--first-writer", type=_positive, default=1, help="number of the first one")
    sheets.add_argument("--per-writer", type=_positive, required=True, help="forms per writer")
    sheets.add_argument("--role", choices=["customer", "officer"], default="customer")
    sheets.add_argument("--seed", type=int, default=0)
    sheets.add_argument("--no-edge-cases", action="store_true", help="no deliberate problems")
    sheets.add_argument("--out", type=Path, required=True)
    sheets.set_defaults(handler=_sheets)
    cards = sub.add_parser("cards", help="synthetic identity cards on scanned pages")
    cards.add_argument("--card", type=Path, required=True, help="card directory")
    cards.add_argument("--count", type=int, required=True, help="at least 4")
    cards.add_argument("--seed", type=int, default=0)
    cards.add_argument("--profile", choices=sorted(PROFILES), default="typical")
    cards.add_argument("--copy", choices=["scan", "photocopy"], default="scan")
    cards.add_argument("--shift", type=float, default=0.0, help="move the print by up to this (mm)")
    cards.add_argument("--out", type=Path, required=True)
    cards.set_defaults(handler=_cards)
    specimens = sub.add_parser("specimens", help="printable photo placeholders and attachment")
    specimens.add_argument("--photo-width", type=float, default=PHOTO_MM[0], help="millimetres")
    specimens.add_argument("--photo-height", type=float, default=PHOTO_MM[1], help="millimetres")
    specimens.add_argument("--out", type=Path, required=True)
    specimens.set_defaults(handler=_specimens)
    simulate = sub.add_parser("simulate", help="simulated scans of filled forms, for rehearsal")
    simulate.add_argument("--form", type=Path, required=True, help="form directory")
    simulate.add_argument("--sheets", type=Path, required=True, help="sheets.json")
    simulate.add_argument("--batch", default="sim")
    simulate.add_argument("--seed", type=int, default=0)
    simulate.add_argument("--profile", choices=sorted(PROFILES), default="typical")
    simulate.add_argument("--mistake-rate", type=float, default=0.02, help="per text field")
    simulate.add_argument("--out", type=Path, required=True)
    simulate.set_defaults(handler=_simulate)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler = args.handler
    result: int = handler(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
