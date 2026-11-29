"""Licence gate for container images (ADR 0033, ADR 0019 §3d).

uv run python tools/ci/check_image_licenses.py image-reports/*.syft.json

Reads Syft's JSON SBOMs and fails unless every package in an image is one we reviewed:

- **Debian packages** come only from the approved distroless base (``APPROVED_DEBS``): glibc,
  the GCC runtime, OpenSSL, zlib, zstd, CA certificates and data packages. A new one, from a base
  update for instance, fails until it is reviewed and added here.
- **Python packages** must be in ``uv.lock`` at the locked version, where ``check_licenses.py``
  already gates their licences; pip must not be there at all.
- **Binaries** found by Syft may only be the interpreter (``python``, the approved standalone
  CPython build) or pip's Windows launchers, which Syft reports inside wheels' metadata.
"""

from __future__ import annotations

import json
import sys
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[2]

APPROVED_DEBS: Final[Mapping[str, str]] = {
    "base-files": "data (os-release, issue); GPL-2 data files, approved 2026-11-29 (ADR 0033)",
    "ca-certificates": "CA bundle data, MPL-2.0 as unmodified data (ADR 0019 §3c)",
    "gcc-14-base": "GCC runtime files, GPL-3 with the GCC runtime exception (ADR 0019 §3d)",
    "libc6": "glibc, LGPL-2.1 system runtime (ADR 0019 §3d)",
    "libcrypt1": "libxcrypt, LGPL-2.1 system runtime, unmodified; web image (approved 2026-11-29)",
    "libgcc-s1": "GCC runtime, GCC runtime exception (ADR 0019 §3d)",
    "libgomp1": "GCC OpenMP runtime, GCC runtime exception (ADR 0019 §3d)",
    "libpcre2-8-0": "PCRE2, BSD-3-Clause; web image (approved 2026-11-29)",
    "libssl3t64": "OpenSSL 3, Apache-2.0",
    "libstdc++6": "GCC C++ runtime, GCC runtime exception (ADR 0019 §3d)",
    "libzstd1": "zstd, BSD-3-Clause (dual with GPL-2; BSD chosen)",
    "media-types": "MIME types data, ad-hoc permissive",
    "nginx": "nginx, BSD-2-Clause; web image (approved 2026-11-29, ADR 0033)",
    "nginx-common": "nginx's mime.types and copyright, BSD-2-Clause; web image",
    "netbase": "data (/etc/services, protocols); GPL-2 data files, approved 2026-11-29 (ADR 0033)",
    "tzdata": "time zone data, public domain",
    "tzdata-legacy": "time zone data, public domain",
    "zlib1g": "zlib, Zlib",
}
APPROVED_BINARIES: Final = {"python": {"3.13.14"}, "nginx": {"1.26.3"}, "Simple Launcher": None}
FORBIDDEN_PYTHON: Final = {"pip", "setuptools", "wheel"}


def locked_versions(lock: Path) -> dict[str, str]:
    data = tomllib.loads(lock.read_text(encoding="utf-8"))
    return {
        str(p["name"]).lower().replace("_", "-"): str(p["version"])
        for p in data.get("package", [])
        if "version" in p
    }


def problems(sbom: Mapping[str, Any], locked: Mapping[str, str]) -> list[str]:
    found: list[str] = []
    for artifact in sbom.get("artifacts", []):
        kind, name, version = artifact["type"], artifact["name"], artifact["version"]
        if kind == "deb":
            if name not in APPROVED_DEBS:
                found.append(f"unreviewed Debian package {name} {version}")
        elif kind == "python":
            key = name.lower().replace("_", "-")
            if key in FORBIDDEN_PYTHON:
                found.append(f"{name} must not ship")
            elif locked.get(key) != version:
                found.append(f"Python package {name} {version} is not in uv.lock at that version")
        elif kind == "binary":
            allowed = APPROVED_BINARIES.get(name, set())
            if allowed is not None and version not in allowed:
                found.append(f"unreviewed binary {name} {version}")
        else:
            found.append(f"unreviewed {kind} package {name} {version}")
    return found


def main(paths: Iterable[str]) -> int:
    locked = locked_versions(ROOT / "uv.lock")
    failed = False
    for path in paths:
        sbom = json.loads(Path(path).read_text(encoding="utf-8"))
        found = problems(sbom, locked)
        image = sbom.get("source", {}).get("name") or Path(path).name
        count = len(sbom.get("artifacts", []))
        if found:
            failed = True
            sys.stdout.write(f"{image}: {len(found)} problem(s) in {count} packages\n")
            sys.stdout.writelines(f"  - {p}\n" for p in found)
        else:
            sys.stdout.write(f"{image}: {count} packages, all reviewed\n")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
