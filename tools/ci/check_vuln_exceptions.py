"""Rules for vulnerability exceptions (docs/security/vulnerability-policy.md §4).

uv run python tools/ci/check_vuln_exceptions.py

An exception lets CI pass on a fixable CRITICAL or HIGH finding, so each one must say why
and when it ends: every entry in the Trivy ignore files below (vulnerabilities, and secrets
Trivy finds in images) needs an ID, a scope, a statement and an expiry at most 93 days away.
The OSV-Scanner exceptions (osv-scanner.toml) follow the same rules; a lockfile finding has no
narrower scope than its ID.
Expired entries fail here too, so a stale file is cleaned up rather than kept as history
(Trivy alone would just stop honouring them).
"""

from __future__ import annotations

import datetime as dt
import re
import sys
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Final

import yaml

ROOT: Final = Path(__file__).resolve().parents[2]
IGNORE_FILES: Final = (
    ROOT / "deploy" / "images" / "trivyignore.yaml",
    ROOT / "deploy" / "compose" / "postgres" / "trivyignore.yaml",
    ROOT / "deploy" / "compose" / "clamav" / "trivyignore.yaml",
)
OSV_FILES: Final = (ROOT / "osv-scanner.toml", ROOT / "frontend" / "osv-scanner.toml")
MAX_DAYS: Final = 93
IDS: Final = {
    "vulnerabilities": re.compile(r"^(CVE-\d{4}-\d{4,}|GHSA(-[23456789cfghjmpqrvwx]{4}){3})$"),
    "secrets": re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$"),  # a Trivy secret rule ID
}


def problems(path: Path, today: dt.date) -> list[str]:
    """Return what is wrong with one ignore file (empty if nothing)."""
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        return [f"{path}: cannot read: {type(e).__name__}"]
    if not isinstance(data, dict):
        return [f"{path}: expected a mapping with 'vulnerabilities'"]
    found = [f"{path}: unsupported section '{k}'" for k in sorted(set(data) - set(IDS))]
    for section, pattern in IDS.items():
        entries = data.get(section) or []
        if not isinstance(entries, list):
            found.append(f"{path}: '{section}' must be a list")
            continue
        seen: set[tuple[str, tuple[str, ...]]] = set()
        for n, entry in enumerate(entries, 1):
            found += _entry(f"{path} {section} {n}", entry, pattern, today, seen)
            if section == "secrets" and isinstance(entry, dict) and not entry.get("paths"):
                found.append(f"{path} {section} {n}: a secret exception must name its paths")
    return found


def osv_problems(path: Path, today: dt.date) -> list[str]:
    """Return what is wrong with one OSV-Scanner configuration (empty if nothing)."""
    if not path.exists():
        return []  # no exceptions
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"{path}: cannot read: {type(e).__name__}"]
    found = [f"{path}: unsupported section '{k}'" for k in sorted(set(data) - {"IgnoredVulns"})]
    entries = data.get("IgnoredVulns", [])
    if not isinstance(entries, list):
        return [*found, f"{path}: 'IgnoredVulns' must be a list"]
    seen: set[tuple[str, tuple[str, ...]]] = set()
    for n, entry in enumerate(entries, 1):
        renamed = entry
        if isinstance(entry, dict):
            renamed = {
                "id": entry.get("id"),
                "statement": entry.get("reason"),
                "expired_at": entry.get("effectiveUntil"),
            }
        found += _entry(f"{path} {n}", renamed, IDS["vulnerabilities"], today, seen)
    return found


def _entry(
    where: str,
    entry: Any,
    pattern: re.Pattern[str],
    today: dt.date,
    seen: set[tuple[str, tuple[str, ...]]],
) -> list[str]:
    if not isinstance(entry, dict):
        return [f"{where}: not a mapping"]
    found: list[str] = []
    vid = entry.get("id")
    if not isinstance(vid, str) or not pattern.match(vid):
        found.append(f"{where}: id must be a CVE or GHSA ID (vulnerabilities) or a rule ID")
    scope: list[str] = []
    for field in ("paths", "purls"):
        values = entry.get(field, [])
        if not isinstance(values, list) or not all(isinstance(v, str) and v for v in values):
            found.append(f"{where}: {field} must be a list of strings")
            continue
        scope += values
    key = (str(vid), tuple(sorted(scope)))
    if key in seen:
        found.append(f"{where}: {vid} is listed twice")
    seen.add(key)
    statement = entry.get("statement")
    if not isinstance(statement, str) or len(statement.split()) < 8:
        found.append(f"{where}: statement must say why the exception is acceptable")
    expiry = entry.get("expired_at")
    if not isinstance(expiry, dt.date):
        found.append(f"{where}: expired_at must be a date (YYYY-MM-DD)")
    elif expiry <= today:
        found.append(f"{where}: {vid} expired on {expiry}: fix it or decide again")
    elif (expiry - today).days > MAX_DAYS:
        found.append(f"{where}: {vid} expires more than {MAX_DAYS} days from today")
    return found


def main(
    files: Iterable[Path] = IGNORE_FILES,
    today: dt.date | None = None,
    osv_files: Iterable[Path] = OSV_FILES,
) -> int:
    day = today or dt.datetime.now(dt.UTC).date()
    found = [p for f in files for p in problems(f, day)]
    found += [p for f in osv_files for p in osv_problems(f, day)]
    for line in found:
        sys.stderr.write(line + "\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
