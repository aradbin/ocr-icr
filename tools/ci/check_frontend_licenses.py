"""License gate for the frontend's npm packages (ADR 0031), with the Python gate's policy.

Run in CI after ``pnpm install --frozen-lockfile`` in ``frontend/``, with pnpm on the PATH::

    uv run --frozen python tools/ci/check_frontend_licenses.py

Every installed package must be in ``docs/licenses.md`` and have an allowed or approved license
(``licenses/policy.toml``). The runtime closure is what ``pnpm licenses list --prod`` reports: the
packages bundled into the shipped static files. Weak copyleft (ADR 0013) passes only outside it.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from check_licenses import Status, evaluate, normalize_name, registered_packages, render

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND = REPO_ROOT / "frontend"


def packages_from_report(report: Mapping[str, Any]) -> list[tuple[str, str, str | None]]:
    """(name, versions, license) from ``pnpm licenses list --json`` (grouped by license)."""
    found: list[tuple[str, str, str | None]] = []
    for license_name, entries in report.items():
        for entry in entries:
            versions = ", ".join(entry.get("versions", []))
            spdx = None if license_name in ("", "UNKNOWN", "Unknown") else license_name
            found.append((str(entry["name"]), versions, spdx))
    return found


def names(packages: Iterable[tuple[str, str, str | None]]) -> set[str]:
    return {normalize_name(name) for name, _, _ in packages}


def pnpm_report(frontend: Path, *, prod: bool) -> dict[str, Any]:
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        raise SystemExit("pnpm not found: run scripts/install-node.sh and add .tools/node/bin")
    args = [pnpm, "licenses", "list", "--json", *(["--prod"] if prod else [])]
    result = subprocess.run(args, cwd=frontend, capture_output=True, text=True, check=True)  # noqa: S603
    report: dict[str, Any] = json.loads(result.stdout or "{}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--policy", type=Path, default=REPO_ROOT / "licenses" / "policy.toml")
    parser.add_argument("--register", type=Path, default=REPO_ROOT / "docs" / "licenses.md")
    parser.add_argument("--frontend", type=Path, default=FRONTEND)
    parser.add_argument("--report", type=Path, help="pnpm licenses list --json output")
    parser.add_argument("--prod-report", type=Path, help="the same with --prod")
    args = parser.parse_args(argv)

    if args.report and args.prod_report:
        everything = json.loads(args.report.read_text(encoding="utf-8"))
        shipped = json.loads(args.prod_report.read_text(encoding="utf-8"))
    else:
        everything = pnpm_report(args.frontend, prod=False)
        shipped = pnpm_report(args.frontend, prod=True)
    policy = tomllib.loads(args.policy.read_text(encoding="utf-8"))
    registered = registered_packages(args.register.read_text(encoding="utf-8"))
    installed = packages_from_report(everything)
    runtime = names(packages_from_report(shipped))
    findings = evaluate(installed, policy, registered, runtime)
    report = render(findings)

    sys.stdout.write(report + "\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as fh:
            fh.write("## Frontend license gate\n\n" + report + "\n")
    failed = [f for f in findings if f.status is Status.FAIL]
    pending = [f for f in findings if f.status is Status.PENDING]
    sys.stdout.write(
        f"\n{len(findings)} npm packages ({len(runtime)} shipped): {len(failed)} failing, "
        f"{len(pending)} pending approval.\n"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
