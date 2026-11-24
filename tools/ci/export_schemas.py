"""Write or check the JSON Schemas in docs/schemas/ (ADR 0006).

uv run --frozen python tools/ci/export_schemas.py          # write
uv run --frozen python tools/ci/export_schemas.py --check  # CI: fail if out of date
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ocricr.core.schemas.export import PUBLIC_SCHEMAS, render, schema_filename

REPO_ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export JSON Schemas of the public schemas.")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "docs" / "schemas")
    parser.add_argument("--check", action="store_true", help="fail if files are out of date")
    args = parser.parse_args(argv)
    stale: list[str] = []
    for name in PUBLIC_SCHEMAS:
        path = args.out / schema_filename(name)
        content = render(name)
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == content:
            continue
        if args.check:
            stale.append(path.name)
        else:
            args.out.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            sys.stdout.write(f"wrote {path.name}\n")
    if stale:
        sys.stdout.write(
            f"out of date: {', '.join(stale)}. Run: uv run python tools/ci/export_schemas.py\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
