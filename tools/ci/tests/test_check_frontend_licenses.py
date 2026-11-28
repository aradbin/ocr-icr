"""The frontend license gate (ADR 0031) on pnpm reports."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from check_frontend_licenses import main, packages_from_report

POLICY = """
[policy]
allowed = ["MIT", "Apache-2.0", "BSD-3-Clause"]
dev_only_allowed = ["MPL-2.0"]
"""
REGISTER = """
| Package | License |
|---|---|
| react | MIT |
| lightningcss | MPL-2.0 |
| @biomejs/biome | MIT OR Apache-2.0 |
| minimatch | BlueOak-1.0.0 |
"""


def report(by_license: dict[str, list[str]]) -> dict[str, list[dict[str, object]]]:
    return {
        lic: [{"name": n, "versions": ["1.0.0"]} for n in names]
        for lic, names in by_license.items()
    }


def run(tmp_path: Path, everything: object, shipped: object) -> int:
    for name, text in {"policy.toml": POLICY, "licenses.md": REGISTER}.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    (tmp_path / "all.json").write_text(json.dumps(everything), encoding="utf-8")
    (tmp_path / "prod.json").write_text(json.dumps(shipped), encoding="utf-8")
    return main(
        [
            "--policy", str(tmp_path / "policy.toml"),
            "--register", str(tmp_path / "licenses.md"),
            "--report", str(tmp_path / "all.json"),
            "--prod-report", str(tmp_path / "prod.json"),
        ]
    )  # fmt: skip


def test_reports_are_flattened() -> None:
    found = packages_from_report(
        {"MIT": [{"name": "react", "versions": ["19.3.1", "19.3.0"]}], "Unknown": [{"name": "x"}]}
    )
    assert found == [("react", "19.3.1, 19.3.0", "MIT"), ("x", "", None)]


def test_allowed_and_dev_only_weak_copyleft_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    everything = report({"MIT": ["react"], "MPL-2.0": ["lightningcss"]})
    everything["MIT OR Apache-2.0"] = [{"name": "@biomejs/biome", "versions": ["2.6.7"]}]
    assert run(tmp_path, everything, report({"MIT": ["react"]})) == 0
    assert "0 failing" in capsys.readouterr().out


def test_weak_copyleft_in_shipped_code_fails(tmp_path: Path) -> None:
    shipped = report({"MPL-2.0": ["lightningcss"]})
    assert run(tmp_path, shipped, shipped) == 1


def test_unapproved_license_fails_even_when_registered(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(tmp_path, report({"BlueOak-1.0.0": ["minimatch"]}), {}) == 1
    assert "not on allowlist" in capsys.readouterr().out


def test_unregistered_package_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(tmp_path, report({"MIT": ["left-pad"]}), {}) == 1
    assert "missing from docs/licenses.md" in capsys.readouterr().out
