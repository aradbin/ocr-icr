"""License gate: every installed third-party package must have an allowed or approved license.

Run in CI after ``uv sync --locked --all-groups``::

    uv run --frozen python tools/ci/check_licenses.py

Fails (exit 1) when a package's license is unknown, not on the allowlist and not approved,
explicitly rejected, or when the package is missing from ``docs/licenses.md``. Packages marked
``pending`` in the policy pass but are reported on every run.

Licenses in ``dev_only_allowed`` (weak copyleft, ADR 0013) pass only for packages outside the
runtime dependency closure of ``runtime_roots``; the same license in the runtime closure fails.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from importlib.metadata import Distribution, distributions
from pathlib import Path
from typing import Any

from packaging.requirements import Requirement

REPO_ROOT = Path(__file__).resolve().parents[2]

# Free-text "License:" values and trove classifiers seen in the wild, mapped to SPDX identifiers.
# Ambiguous values (e.g. plain "BSD") are deliberately absent: they need a per-package override.
_TEXT_TO_SPDX: Mapping[str, str] = {
    "mit": "MIT",
    "mit license": "MIT",
    "apache 2.0": "Apache-2.0",
    "apache-2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "bsd 2-clause license": "BSD-2-Clause",
    "bsd-2-clause": "BSD-2-Clause",
    "bsd 3-clause license": "BSD-3-Clause",
    "bsd-3-clause": "BSD-3-Clause",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "mpl-2.0": "MPL-2.0",
    "python software foundation license": "PSF-2.0",
    "psf-2.0": "PSF-2.0",
    "postgresql license": "PostgreSQL",
    "isc license (iscl)": "ISC",
}

_TOKEN = re.compile(r"\(|\)|[A-Za-z0-9.+\-]+")


class Status(StrEnum):
    OK = "ok"
    PENDING = "pending"
    FAIL = "fail"


@dataclass(frozen=True)
class Finding:
    package: str
    version: str
    license: str
    status: Status
    reason: str


def normalize_name(name: str) -> str:
    """PEP 503 normalization."""
    return re.sub(r"[-_.]+", "-", name).lower()


def license_from_metadata(dist: Distribution) -> str | None:
    """Best-effort SPDX expression from core metadata; None if it cannot be determined."""
    meta = dist.metadata
    return license_from_fields(
        meta.get("License-Expression"), meta.get("License"), meta.get_all("Classifier") or []
    )


def license_from_fields(
    expression: str | None, text: str | None, classifiers: Iterable[str]
) -> str | None:
    """SPDX expression from the License-Expression, License and Classifier metadata fields."""
    if expression:
        return expression.strip()
    text = (text or "").strip()
    if text and "\n" not in text and text.lower() in _TEXT_TO_SPDX:
        return _TEXT_TO_SPDX[text.lower()]
    for classifier in classifiers:
        if classifier.startswith("License ::"):
            leaf = classifier.rsplit("::", 1)[-1].strip().lower()
            if leaf in _TEXT_TO_SPDX:
                return _TEXT_TO_SPDX[leaf]
    return None


def expression_allowed(expression: str, allowed: set[str], exceptions: set[str]) -> bool:
    """Evaluate an SPDX expression against the allowlist.

    OR needs one allowed branch, AND needs all, WITH needs both parts. Raises ValueError on
    malformed expressions.
    """
    tokens: list[str] = _TOKEN.findall(expression)
    if "".join(tokens) != re.sub(r"\s+", "", expression):
        raise ValueError(f"unexpected characters in license expression {expression!r}")
    pos = 0

    def peek() -> str | None:
        return tokens[pos] if pos < len(tokens) else None

    def take() -> str:
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError(f"truncated license expression {expression!r}")
        pos += 1
        return tokens[pos - 1]

    def parse_or() -> bool:
        result = parse_and()
        while peek() == "OR":
            take()
            result = parse_and() or result
        return result

    def parse_and() -> bool:
        result = parse_with()
        while peek() == "AND":
            take()
            result = parse_with() and result
        return result

    def parse_with() -> bool:
        result = parse_atom()
        if peek() == "WITH":
            take()
            exception = take()
            result = result and exception in exceptions
        return result

    def parse_atom() -> bool:
        token = take()
        if token == "(":  # noqa: S105 - a parser token, not a password
            result = parse_or()
            if take() != ")":
                raise ValueError(f"unbalanced parentheses in {expression!r}")
            return result
        if token in {")", "AND", "OR", "WITH"}:
            raise ValueError(f"unexpected {token!r} in {expression!r}")
        return token in allowed

    result = parse_or()
    if pos != len(tokens):
        raise ValueError(f"trailing tokens in license expression {expression!r}")
    return result


def registered_packages(register_markdown: str) -> set[str]:
    """Package names in the first column of Markdown tables in docs/licenses.md."""
    names: set[str] = set()
    for line in register_markdown.splitlines():
        if line.startswith("|") and not line.startswith("|---"):
            first = line.strip("|").split("|", 1)[0].strip().strip("`")
            if first:
                names.add(normalize_name(first))
    return names


def runtime_closure(roots: Iterable[str], requires: Mapping[str, list[str]]) -> set[str]:
    """Normalized names of ``roots`` and everything they need at runtime (extras followed).

    ``requires`` maps package names to their ``Requires-Dist`` strings.
    """
    requires = {normalize_name(k): v for k, v in requires.items()}
    seen: set[str] = set()
    pending: list[tuple[str, frozenset[str]]] = [(normalize_name(r), frozenset()) for r in roots]
    visited: set[tuple[str, frozenset[str]]] = set()
    while pending:
        name, extras = pending.pop()
        if (name, extras) in visited:
            continue
        visited.add((name, extras))
        seen.add(name)
        for spec in requires.get(name, []):
            req = Requirement(spec)
            active = req.marker is None or any(
                req.marker.evaluate({"extra": e}) for e in (extras or {""})
            )
            if active:
                pending.append((normalize_name(req.name), frozenset(req.extras)))
    return seen


def evaluate(
    packages: Iterable[tuple[str, str, str | None]],
    policy: Mapping[str, Any],
    registered: set[str],
    runtime: set[str] | None = None,
) -> list[Finding]:
    """Evaluate (name, version, metadata license) triples against the policy and register.

    ``runtime`` holds the normalized names in the runtime closure; None treats every package as
    runtime (the strictest interpretation).
    """
    rules = policy.get("policy", {})
    allowed = set(rules.get("allowed", []))
    dev_allowed = allowed | set(rules.get("dev_only_allowed", []))
    exceptions = set(rules.get("allowed_exceptions", []))
    ignored = {normalize_name(n) for n in rules.get("ignore", [])}
    overrides = {normalize_name(k): v for k, v in policy.get("packages", {}).items()}

    findings: list[Finding] = []
    for name, version, metadata_license in sorted(packages, key=lambda p: normalize_name(p[0])):
        key = normalize_name(name)
        if key in ignored:
            continue
        entry = overrides.get(key, {})
        license_expr = entry.get("license") or metadata_license or "UNKNOWN"

        def finding(status: Status, reason: str) -> Finding:
            return Finding(name, version, license_expr, status, reason)  # noqa: B023

        if key not in registered:
            findings.append(finding(Status.FAIL, "missing from docs/licenses.md"))
            continue
        decision = entry.get("status")
        if decision == "rejected":
            findings.append(finding(Status.FAIL, f"rejected ({entry.get('reference', '')})"))
        elif decision == "approved":
            findings.append(finding(Status.OK, f"approved ({entry.get('reference', '')})"))
        elif decision == "pending":
            findings.append(finding(Status.PENDING, f"pending ({entry.get('reference', '')})"))
        elif decision is not None:
            findings.append(finding(Status.FAIL, f"invalid status {decision!r} in policy"))
        elif license_expr == "UNKNOWN":
            findings.append(finding(Status.FAIL, "license unknown: add an override to the policy"))
        else:
            is_runtime = runtime is None or key in runtime
            try:
                ok = expression_allowed(license_expr, allowed, exceptions)
                dev_ok = expression_allowed(license_expr, dev_allowed, exceptions)
            except ValueError as exc:
                findings.append(finding(Status.FAIL, str(exc)))
                continue
            if ok:
                findings.append(finding(Status.OK, "allowlisted"))
            elif dev_ok and not is_runtime:
                findings.append(finding(Status.OK, "dev-only weak copyleft (ADR 0013)"))
            elif dev_ok:
                findings.append(
                    finding(Status.FAIL, "weak copyleft in the runtime closure: needs approval")
                )
            else:
                findings.append(finding(Status.FAIL, "not on allowlist: needs human approval"))
    return findings


def render(findings: list[Finding]) -> str:
    lines = ["| Package | Version | License | Result | Reason |", "|---|---|---|---|---|"]
    order = {Status.FAIL: 0, Status.PENDING: 1, Status.OK: 2}
    for f in sorted(findings, key=lambda f: (order[f.status], normalize_name(f.package))):
        lines.append(f"| {f.package} | {f.version} | {f.license} | {f.status} | {f.reason} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--policy", type=Path, default=REPO_ROOT / "licenses" / "policy.toml")
    parser.add_argument("--register", type=Path, default=REPO_ROOT / "docs" / "licenses.md")
    args = parser.parse_args(argv)

    policy = tomllib.loads(args.policy.read_text(encoding="utf-8"))
    registered = registered_packages(args.register.read_text(encoding="utf-8"))
    dists = list(distributions())
    installed = [(str(d.metadata["Name"]), d.version, license_from_metadata(d)) for d in dists]
    requires = {str(d.metadata["Name"]): d.requires or [] for d in dists}
    runtime = runtime_closure(policy.get("policy", {}).get("runtime_roots", []), requires)
    findings = evaluate(installed, policy, registered, runtime)
    report = render(findings)

    sys.stdout.write(report + "\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as fh:
            fh.write("## License gate\n\n" + report + "\n")

    failed = [f for f in findings if f.status is Status.FAIL]
    pending = [f for f in findings if f.status is Status.PENDING]
    sys.stdout.write(
        f"\n{len(findings)} packages: {len(failed)} failing, {len(pending)} pending approval.\n"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
