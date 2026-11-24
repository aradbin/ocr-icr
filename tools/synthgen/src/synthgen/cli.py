"""Command line.

synthgen template --form forms/demo-aof
synthgen generate --form forms/demo-aof --count 100 --seed 42 --writers 20 --out out/synth
    [--profile none|clean|typical|harsh] [--no-edge-cases]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from synthgen.config import EdgeCaseRates, load_config
from synthgen.generate import generate_dataset
from synthgen.scan import PROFILES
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler = args.handler
    result: int = handler(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
