"""Command line (run inside the controlled environment).

    anonymize pair --sheets sheets.json --batch scans/batch.json --forms forms --out paired/
    anonymize pseudonymize --intake intake.json --forms forms --out pseudo/ \\
        --mapping-out /secure/mapping.json [--no-mask]
    anonymize replace --scans pseudo/scans.json --forms forms --out derived/ [--seed 0]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import numpy as np
from PIL import Image

from anonymize.pair import PairingInputError, pair_batches
from anonymize.pseudonymize import clean_png, pseudonymize
from anonymize.replace import default_config, replace_document
from evalharness.data import load_form_dirs
from labeling.export import scan_items
from ocricr.core.ids import DocumentId, PageId, TenantId
from ocricr.core.schemas.common import SCHEMA_VERSION
from ocricr.core.schemas.dataset import DatasetItem, DatasetManifest, DatasetProvenance, FileRef
from ocricr.core.schemas.lifecycle import DocumentState, FieldState
from ocricr.core.schemas.result import (
    DocumentResult,
    FieldResult,
    FinalValue,
    PageResult,
    RuleActor,
    StateChange,
)
from ocricr.ingestion.api import SandboxDecoder
from ocricr.pipeline.api import load_catalog_form
from synthgen.config import load_config
from synthgen.sheets import load_sheets
from synthgen.writers import make_writer

ACTOR = RuleActor(rule="synthetic_replacement")
TENANT = TenantId.parse("ten_" + "0" * 31 + "3")


def _pair(args: argparse.Namespace) -> int:
    forms = [load_catalog_form(p) for p in sorted(args.forms.rglob("form.yaml"))]
    try:
        report = pair_batches(
            args.batch, load_sheets(args.sheets), forms, args.out, SandboxDecoder()
        )
    except PairingInputError as exc:
        sys.stderr.write(f"cannot pair: {exc}\n")
        return 2
    sys.stdout.write(
        f"paired {report.paired} form(s); {len(report.queue)} group(s) for a supervisor, "
        f"{len(report.sheets_not_scanned)} sheet(s) not scanned (see pairing.json)\n"
    )
    for reason, count in sorted(Counter(g.reason.value for g in report.queue).items()):
        sys.stdout.write(f"  {reason}: {count}\n")
    return 0


def _pseudonymize(args: argparse.Namespace) -> int:
    if args.mapping_out.resolve().is_relative_to(args.out.resolve()):
        sys.stderr.write("--mapping-out must be outside --out: the mapping is kept apart\n")
        return 2
    items = pseudonymize(
        args.intake, load_form_dirs(args.forms), args.out, args.mapping_out, mask=not args.no_mask
    )
    sys.stdout.write(f"pseudonymized {len(items)} documents into {args.out}\n")
    return 0


def _replace(args: argparse.Namespace) -> int:
    forms = load_form_dirs(args.forms)
    source = args.scans.parent
    rng = np.random.default_rng(args.seed)
    at = datetime.now(UTC)
    items, review = [], {}
    for index, item in enumerate(scan_items(args.scans)):
        form, form_dir = forms[f"{item.form_id}@{item.form_version}"]
        config_path = form_dir / "synth.yaml"
        config = load_config(config_path) if config_path.is_file() else default_config()
        templates = {
            p.number: Image.open(form_dir / p.template.path) for p in form.pages if p.template
        }
        pages = [Image.open(source / p.path).convert("L") for p in item.pages]
        result = replace_document(
            pages, form, templates, config, make_writer(index, args.seed), rng
        )
        refs = []
        for number, page in enumerate(result.pages, start=1):
            rel = f"items/{item.item_id}/page-{number}.png"
            data = clean_png(page, round(page.info.get("dpi", (300, 300))[0]))
            (args.out / rel).parent.mkdir(parents=True, exist_ok=True)
            (args.out / rel).write_bytes(data)
            refs.append(FileRef(path=rel, sha256=hashlib.sha256(data).hexdigest()))
        chain = [
            None,
            DocumentState.RECEIVED,
            DocumentState.PREPROCESSED,
            DocumentState.CLASSIFIED,
            DocumentState.EXTRACTED,
            DocumentState.VERIFIED,
        ]
        truth = DocumentResult(
            schema_version=SCHEMA_VERSION,
            document_id=DocumentId.new(),
            tenant_id=TENANT,
            state=DocumentState.VERIFIED,
            history=tuple(
                StateChange(from_state=a, to_state=b, at=at, actor=ACTOR)
                for a, b in pairwise(chain)
                if b is not None
            ),
            pages=tuple(
                PageResult(
                    page_id=PageId.new(),
                    source_index=i,
                    role="unknown",
                    image_key=r.path,
                    image_sha256=r.sha256,
                    width_px=p.width,
                    height_px=p.height,
                )
                for i, (r, p) in enumerate(zip(refs, result.pages, strict=True))
            ),
            fields=tuple(
                FieldResult(
                    name=n,
                    state=FieldState.FINAL,
                    final=FinalValue(
                        value=v.written, normalized=v.normalized, produced_by=ACTOR, at=at
                    ),
                )
                for n, v in result.values.items()
            ),
        )
        truth_rel = f"items/{item.item_id}/truth.json"
        truth_bytes = truth.model_dump_json(indent=2).encode("utf-8")
        (args.out / truth_rel).write_bytes(truth_bytes)
        items.append(
            DatasetItem(
                item_id=item.item_id,
                split=item.split,
                group_key=item.group_key,
                form_id=item.form_id,
                form_version=item.form_version,
                pages=tuple(refs),
                ground_truth=FileRef(
                    path=truth_rel, sha256=hashlib.sha256(truth_bytes).hexdigest()
                ),
            )
        )
        review[item.item_id] = {
            "needs_review": result.needs_review,
            "unmatched_pages": result.unmatched_pages,
            "flagged_fields": {str(r.form_page): r.flagged for r in result.reports if r.flagged},
        }
    manifest = DatasetManifest(
        schema_version=SCHEMA_VERSION,
        dataset_id=args.dataset_id,
        version="0.1.0",
        provenance=DatasetProvenance.SYNTHETIC,
        created_at=at,
        description="Synthetic replacement of real scans: NOT cleared to leave until reviewed",
        generator=f"anonymize replace --seed {args.seed}",
        items=tuple(items),
    )
    (args.out / "manifest.json").write_text(manifest.model_dump_json(indent=2), "utf-8")
    (args.out / "review.json").write_text(json.dumps(review, indent=2), "utf-8")
    flagged = sum(bool(v["needs_review"]) for v in review.values())
    sys.stdout.write(f"replaced {len(items)} documents; {flagged} need review (see review.json)\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="anonymize", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("pair", help="pair collected scans with their instruction sheets")
    m.add_argument("--sheets", type=Path, nargs="+", required=True, help="sheets.json files")
    m.add_argument("--batch", type=Path, nargs="+", required=True, help="batch.json files")
    m.add_argument("--forms", type=Path, required=True)
    m.add_argument("--out", type=Path, required=True)
    m.set_defaults(handler=_pair)
    p = sub.add_parser("pseudonymize", help="strip metadata, opaque ids, mask photos/signatures")
    p.add_argument("--intake", type=Path, required=True)
    p.add_argument("--forms", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--mapping-out", type=Path, required=True)
    p.add_argument("--no-mask", action="store_true")
    p.set_defaults(handler=_pseudonymize)
    r = sub.add_parser("replace", help="synthetic replacement of all handwriting")
    r.add_argument("--scans", type=Path, required=True, help="scans.json or a dataset manifest")
    r.add_argument("--forms", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--dataset-id", default="replaced")
    r.set_defaults(handler=_replace)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.handler(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
