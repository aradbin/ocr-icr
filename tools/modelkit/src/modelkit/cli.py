"""Command line, on a build machine with internet access (``fetch``) or the signing machine.

modelkit fetch --model ppocr_v6_medium_rec --out out/models
modelkit keygen --private model-signing.key --public model-signing.pub
modelkit sign --package out/models/ppocr_v6_medium_rec/6.0.0 --key model-signing.key
modelkit verify --package out/models/ppocr_v6_medium_rec/6.0.0 --trusted model-signing.pub
"""

from __future__ import annotations

import argparse
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from modelkit.package import PackageError, build, new_key, sign
from modelkit.sources import SOURCES
from ocricr.ml.api import ModelError, TrustedKeys, verify_directory


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=300) as response:  # noqa: S310 - pinned https URL
        data: bytes = response.read()
    return data


def _fetch(args: argparse.Namespace) -> None:
    source = SOURCES[args.model]
    model = _download(source.url("inference.onnx"))
    config = _download(source.url("inference.yml"))
    directory = build(source, model, config, args.out, datetime.now(UTC))
    sys.stdout.write(f"packaged {directory} (unsigned)\n")


def _keygen(args: argparse.Namespace) -> None:
    sys.stdout.write(f"key {new_key(args.private, args.public)}\n")


def _sign(args: argparse.Namespace) -> None:
    sys.stdout.write(f"signed with key {sign(args.package, args.key)}\n")


def _verify(args: argparse.Namespace) -> None:
    model = verify_directory(args.package, TrustedKeys.from_files(args.trusted))
    sys.stdout.write(f"verified {model.component.name} {model.component.version}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="modelkit", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser("fetch", help="download a pinned model and package it, unsigned")
    fetch.add_argument("--model", choices=sorted(SOURCES), required=True)
    fetch.add_argument("--out", type=Path, required=True)
    fetch.set_defaults(handler=_fetch)
    keygen = sub.add_parser("keygen", help="new key pair for development and demos")
    keygen.add_argument("--private", type=Path, required=True)
    keygen.add_argument("--public", type=Path, required=True)
    keygen.set_defaults(handler=_keygen)
    signing = sub.add_parser("sign", help="sign a package")
    signing.add_argument("--package", type=Path, required=True)
    signing.add_argument("--key", type=Path, required=True)
    signing.set_defaults(handler=_sign)
    verify = sub.add_parser("verify", help="check a package as the worker does")
    verify.add_argument("--package", type=Path, required=True)
    verify.add_argument("--trusted", type=Path, action="append", required=True)
    verify.set_defaults(handler=_verify)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.handler(args)
    except (ModelError, PackageError, OSError) as exc:
        sys.stderr.write(f"modelkit: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
