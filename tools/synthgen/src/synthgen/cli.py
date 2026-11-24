"""Command line: ``synthgen template --form forms/demo-aof`` (step 7 adds ``generate``)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="synthgen", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    template = sub.add_parser("template", help="render blank template pages and printable PDF")
    template.add_argument("--form", type=Path, required=True, help="form directory")
    template.set_defaults(handler=_template)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler = args.handler
    result: int = handler(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
