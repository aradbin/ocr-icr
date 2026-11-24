"""Synthetic-data guard: every image or PDF in the repository must carry a provenance record.

BUILD_PLAN §1 rule 8 forbids real customer data in the repository. This gate makes that mechanical:
each tracked media file must be listed, with its SHA-256, in the nearest ``PROVENANCE.toml`` in its
directory or a parent directory, with an allowed origin. Example::

    origin = "synthetic"   # or "illustration": diagrams and UI mock-ups with no document data
    generator = "tools/synthgen --form forms/demo-aof --seed 42"

    [files]
    "page-1.png" = "<sha256 hex>"

Run in CI::

    uv run --frozen python tools/ci/check_media_provenance.py
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[2]
MEDIA_SUFFIXES = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".jp2", ".tif", ".tiff", ".bmp", ".gif",
        ".webp", ".heic", ".pdf", ".djvu",
    }
)  # fmt: skip
ALLOWED_ORIGINS = frozenset({"synthetic", "illustration"})
MANIFEST_NAME = "PROVENANCE.toml"


@dataclass(frozen=True)
class Problem:
    path: str
    reason: str


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_manifest(root: Path, rel: PurePosixPath) -> tuple[Path, PurePosixPath] | None:
    """Nearest PROVENANCE.toml at or above the file's directory, and the path relative to it."""
    for parent in rel.parents:
        candidate = root / parent / MANIFEST_NAME
        if candidate.is_file():
            return candidate, rel.relative_to(parent)
    return None


def check(root: Path, tracked: Iterable[str]) -> list[Problem]:
    problems: list[Problem] = []
    for name in sorted(tracked):
        rel = PurePosixPath(name)
        if rel.suffix.lower() not in MEDIA_SUFFIXES:
            continue
        found = find_manifest(root, rel)
        if found is None:
            problems.append(Problem(name, f"no {MANIFEST_NAME} in this or any parent directory"))
            continue
        manifest_path, rel_to_manifest = found
        try:
            manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            problems.append(Problem(name, f"unreadable {manifest_path.relative_to(root)}: {exc}"))
            continue
        origin = manifest.get("origin")
        if origin not in ALLOWED_ORIGINS:
            problems.append(Problem(name, f"origin {origin!r} not in {sorted(ALLOWED_ORIGINS)}"))
            continue
        if not manifest.get("generator"):
            problems.append(Problem(name, "manifest has no 'generator' (how was this made?)"))
            continue
        expected = manifest.get("files", {}).get(str(rel_to_manifest))
        if expected is None:
            problems.append(Problem(name, f"not listed in {manifest_path.relative_to(root)}"))
            continue
        actual = sha256_of(root / rel)
        if actual != str(expected).lower():
            problems.append(Problem(name, "SHA-256 does not match the provenance record"))
    return problems


def git_tracked_files(root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    )
    return [p for p in result.stdout.decode("utf-8").split("\0") if p]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check provenance of media files in the repo.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    problems = check(args.root, git_tracked_files(args.root))
    for p in problems:
        sys.stdout.write(f"{p.path}: {p.reason}\n")
    if problems:
        sys.stdout.write(
            f"\n{len(problems)} media file(s) without valid provenance. "
            "Real documents must never be committed (CLAUDE.md rule 1).\n"
        )
        return 1
    sys.stdout.write("All media files have valid synthetic/illustration provenance.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
