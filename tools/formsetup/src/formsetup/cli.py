"""Command line. The guide is docs/form-setup-guide.md.

formsetup draft blank.pdf --out DIR --form-id bank.aof --title "Account opening form" [--pages 2-5]
formsetup build DIR            # after correcting DIR/fields.csv
formsetup try DIR [--with OTHER_DIR ...]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from formsetup.build import FORM_FILE, SHEET_FILE, build, draft
from formsetup.labels import TesseractReader
from formsetup.pages import SetupError, parse_pages, read_blank
from formsetup.presets import load_presets
from formsetup.trial import try_form
from ocricr.ingestion.api import DecodeRejected
from ocricr.pipeline.api import CatalogError, load_catalog_form, render_preview


def _preview(directory: Path) -> Path:
    out = directory / "preview.html"
    out.write_text(render_preview(load_catalog_form(directory / FORM_FILE)), encoding="utf-8")
    return out


def _draft(args: argparse.Namespace) -> int:
    pages = read_blank(args.blank, args.pages)
    for number, page in enumerate(pages, start=1):
        for note in page.notes:
            sys.stderr.write(f"page {number}: {note}\n")
    reader = TesseractReader()
    if not reader.available:
        sys.stderr.write("Tesseract is not installed: labels and names are left for you\n")
    rows = draft(
        args.out,
        pages,
        reader,
        load_presets(),
        form_id=args.form_id,
        title=args.title,
        document_type=args.document_type,
        version=args.version,
    )
    kept = [r for r in rows if r.keep == "yes"]
    unnamed = sum(not r.label for r in kept)
    sys.stdout.write(
        f"{len(pages)} page(s), {len(kept)} boxes proposed, {unnamed} without a label, "
        f"{len(rows) - len(kept)} left out as doubtful\n"
    )
    build(args.out, load_presets())
    sys.stdout.write(f"open {_preview(args.out)}, correct {args.out / SHEET_FILE}, then build\n")
    return 0


def _build(args: argparse.Namespace) -> int:
    definition = build(args.directory, load_presets(), force=args.force)
    critical = sum(f.criticality.value == "critical" for f in definition.fields)
    sys.stdout.write(
        f"{definition.key}: {len(definition.fields)} fields, {critical} critical (keyed twice); "
        f"check {_preview(args.directory)}\n"
    )
    return 0


def _try(args: argparse.Namespace) -> int:
    form = load_catalog_form(args.directory / FORM_FILE)
    others = [load_catalog_form(other / FORM_FILE) for other in args.others]
    trials = try_form(form, others)
    for trial in trials:
        sys.stdout.write(
            f"page {trial.page}: identified {trial.identified}/{trial.scans}, "
            f"aligned {trial.aligned}/{trial.scans} {'ok' if trial.passed else 'PROBLEM'}\n"
        )
    return 0 if all(t.passed for t in trials) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="formsetup", description="From a blank form to form.yaml")
    sub = parser.add_subparsers(dest="command", required=True)
    new = sub.add_parser("draft", help="find boxes and labels on a blank form")
    new.add_argument("blank", type=Path, help="PDF, TIFF, PNG or JPEG of the blank form")
    new.add_argument("--out", type=Path, required=True, help="new form directory")
    new.add_argument("--form-id", required=True, help="e.g. demo_bank.aof")
    new.add_argument("--title", required=True, help="the form's title, in English")
    new.add_argument("--document-type", default="account_opening_form")
    new.add_argument("--version", default="1.0.0")
    new.add_argument("--pages", type=parse_pages, help="pages to fill in, e.g. 2-4,7 (all)")
    new.set_defaults(handler=_draft)
    make = sub.add_parser("build", help="form.yaml and preview from the corrected fields.csv")
    make.add_argument("directory", type=Path)
    make.add_argument("--force", action="store_true", help="replace a hand-edited form.yaml")
    make.set_defaults(handler=_build)
    attempt = sub.add_parser("try", help="simulated scans: is each page identified and aligned?")
    attempt.add_argument("directory", type=Path)
    attempt.add_argument(
        "--with",
        dest="others",
        type=Path,
        action="append",
        default=[],
        help="another form of the customer that must not be confused with it",
    )
    attempt.set_defaults(handler=_try)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result: int = args.handler(args)
    except (SetupError, CatalogError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    except DecodeRejected as exc:
        sys.stderr.write(f"the file was refused: {exc.reason}\n")
        return 1
    except (OSError, yaml.YAMLError) as exc:
        sys.stderr.write(f"could not read or write the form: {type(exc).__name__}\n")
        return 1
    return result


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
