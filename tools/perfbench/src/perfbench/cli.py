"""Command line.

    perfbench run --out perf.json [--only NAME]
    perfbench compare --base base1.json [--base base2.json] --head head1.json [--head ...] \\
        [--threshold 0.10] [--summary out.md]   (exit code 1 on a regression)
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from perfbench.core import PerfReport, compare, render_comparison, run
from perfbench.suite import build


def _run(args: argparse.Namespace) -> int:
    report = run(build(), args.only)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    for name, t in report.benchmarks.items():
        sys.stdout.write(
            f"{name:40} median {t.median_s * 1000:9.2f} ms  p95 {t.p95_s * 1000:9.2f} ms\n"
        )
    sys.stdout.write(f"peak RSS {report.peak_rss_mb:.0f} MB\n")
    return 0


def _compare(args: argparse.Namespace) -> int:
    def load(paths: list[Path]) -> list[PerfReport]:
        return [PerfReport.model_validate_json(p.read_text(encoding="utf-8")) for p in paths]

    rows = compare(load(args.base), load(args.head), args.threshold)
    text = render_comparison(rows, args.threshold)
    sys.stdout.write(text)
    summary = args.summary or os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as fh:
            fh.write(text)
    return 1 if any(r.regression for r in rows) else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="perfbench", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="run the benchmark suite")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--only", help="run benchmarks whose name contains this text")
    r.set_defaults(handler=_run)
    c = sub.add_parser("compare", help="compare runs; exit 1 on a regression")
    c.add_argument("--base", type=Path, action="append", required=True)
    c.add_argument("--head", type=Path, action="append", required=True)
    c.add_argument("--threshold", type=float, default=0.10)
    c.add_argument("--summary", type=Path)
    c.set_defaults(handler=_compare)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.handler(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
