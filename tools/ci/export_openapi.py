"""Write or check the OpenAPI document of /api/v1 in docs/api/ (Phase 1 plan §5.9; ADR 0037).

uv run --frozen python tools/ci/export_openapi.py          # write
uv run --frozen python tools/ci/export_openapi.py --check  # CI: fail if out of date
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from prometheus_client import CollectorRegistry

from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.ratelimit import Unlimited

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO_ROOT / "docs" / "api" / "openapi.v1.json"


def render() -> str:
    app = create_app(ApiConfig(Unlimited(), CollectorRegistry(), docs=True), routers())
    return json.dumps(app.openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export the OpenAPI document of /api/v1.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--check", action="store_true", help="fail if the file is out of date")
    args = parser.parse_args(argv)
    content = render()
    current = args.out.read_text(encoding="utf-8") if args.out.exists() else None
    if current == content:
        return 0
    if args.check:
        sys.stdout.write(
            f"out of date: {args.out.name}. Run: uv run python tools/ci/export_openapi.py\n"
        )
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(content, encoding="utf-8")
    sys.stdout.write(f"wrote {args.out.name}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
