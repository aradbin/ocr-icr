from pathlib import Path
from typing import Any

import pytest

from check_licenses import (
    Status,
    evaluate,
    expression_allowed,
    license_from_fields,
    main,
    registered_packages,
    runtime_closure,
)

ALLOWED = {"MIT", "Apache-2.0", "BSD-3-Clause"}
EXCEPTIONS = {"LLVM-exception"}


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("MIT", True),
        ("GPL-3.0-only", False),
        ("MIT OR GPL-3.0-only", True),
        ("GPL-3.0-only OR MIT", True),
        ("MIT AND GPL-3.0-only", False),
        ("MIT AND Apache-2.0", True),
        ("(MIT OR GPL-2.0-only) AND BSD-3-Clause", True),
        ("(MIT OR GPL-2.0-only) AND AGPL-3.0-only", False),
        ("Apache-2.0 WITH LLVM-exception", True),
        ("Apache-2.0 WITH Classpath-exception-2.0", False),
        ("GPL-2.0-only WITH LLVM-exception", False),
    ],
)
def test_expression_allowed(expression: str, expected: bool) -> None:
    assert expression_allowed(expression, ALLOWED, EXCEPTIONS) is expected


@pytest.mark.parametrize("bad", ["MIT OR", "(MIT", "MIT)", "MIT GPL", "AND MIT", "MIT; rm -rf"])
def test_malformed_expressions_raise(bad: str) -> None:
    with pytest.raises(ValueError, match=r"license expression|unexpected|unbalanced|truncated"):
        expression_allowed(bad, ALLOWED, EXCEPTIONS)


def test_registered_packages_reads_first_table_column() -> None:
    md = (
        "# x\n\n| Package | License |\n|---|---|\n"
        "| typing_extensions | PSF |\n| `Foo.Bar` | MIT |\n"
    )
    assert registered_packages(md) == {"package", "typing-extensions", "foo-bar"}


POLICY: dict[str, Any] = {
    "policy": {
        "allowed": sorted(ALLOWED),
        "dev_only_allowed": ["MPL-2.0", "LGPL-3.0-only"],
        "ignore": ["ocricr"],
    },
    "packages": {
        "ambiguous": {"license": "BSD-3-Clause"},
        "waiting": {"status": "pending", "reference": "Q3"},
        "blocked": {"status": "rejected", "reference": "ADR 9"},
        "signed-off": {"status": "approved", "reference": "2026-11-24"},
        "typo": {"status": "aproved"},
    },
}


def _status(name: str, license_expr: str | None, registered: set[str] | None = None) -> Status:
    reg = {name} if registered is None else registered
    findings = evaluate([(name, "1.0", license_expr)], POLICY, reg)
    assert len(findings) == 1
    return findings[0].status


def test_allowlisted_license_passes() -> None:
    assert _status("good", "MIT") is Status.OK


def test_copyleft_fails() -> None:
    assert _status("copyleft", "AGPL-3.0-only") is Status.FAIL


def test_unknown_license_fails_without_override() -> None:
    assert _status("mystery", None) is Status.FAIL


def test_override_resolves_ambiguous_metadata() -> None:
    assert _status("ambiguous", None) is Status.OK


def test_pending_passes_but_is_reported() -> None:
    assert _status("waiting", "MPL-2.0") is Status.PENDING


def test_rejected_fails_even_if_license_allowed() -> None:
    assert _status("blocked", "MIT") is Status.FAIL


def test_approved_passes_even_if_license_not_allowlisted() -> None:
    assert _status("signed-off", "MPL-2.0") is Status.OK


def test_invalid_status_fails() -> None:
    assert _status("typo", "MIT") is Status.FAIL


def test_unregistered_package_fails() -> None:
    assert _status("good", "MIT", registered=set()) is Status.FAIL


def test_name_normalization_matches_register() -> None:
    assert _status("Signed_Off", "MPL-2.0", registered={"signed-off"}) is Status.OK


def test_workspace_packages_are_ignored() -> None:
    assert evaluate([("ocricr", "0.0.0", None)], POLICY, set()) == []


@pytest.mark.parametrize(
    ("expression", "text", "classifiers", "expected"),
    [
        ("Apache-2.0 OR MIT", "ignored", [], "Apache-2.0 OR MIT"),
        (None, "MIT License", [], "MIT"),
        (None, "BSD", [], None),  # ambiguous: needs an override
        (None, "MIT\n\nPermission is hereby granted...", [], None),  # full text is not parsed
        (None, None, ["License :: OSI Approved :: Apache Software License"], "Apache-2.0"),
        (None, None, ["License :: OSI Approved :: BSD License"], None),
        (None, "", ["Programming Language :: Python"], None),
    ],
)
def test_license_from_fields(
    expression: str | None, text: str | None, classifiers: list[str], expected: str | None
) -> None:
    assert license_from_fields(expression, text, classifiers) == expected


def test_main_passes_on_repository_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert main([]) == 0
    assert "0 failing" in capsys.readouterr().out
    assert summary.read_text(encoding="utf-8").startswith("## License gate")


def test_main_fails_when_register_is_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    register = tmp_path / "licenses.md"
    register.write_text("# empty\n", encoding="utf-8")
    assert main(["--register", str(register)]) == 1


def test_runtime_closure_follows_requirements_markers_and_extras() -> None:
    requires = {
        "app": [
            "lib-a>=1",
            'lib-b; extra == "fast"',
            "lib-c[speed]",
            'win-only; sys_platform == "x"',
        ],
        "lib_a": ["Shared_Dep"],
        "lib-b": [],
        "lib-c": ['turbo; extra == "speed"', 'docs; extra == "docs"'],
        "shared-dep": ["app"],  # cycles are fine
    }
    assert runtime_closure(["App"], requires) == {"app", "lib-a", "shared-dep", "lib-c", "turbo"}


def test_weak_copyleft_allowed_only_outside_runtime() -> None:
    packages = [("dev-tool", "1", "MPL-2.0"), ("shipped", "1", "MPL-2.0")]
    findings = {
        f.package: f for f in evaluate(packages, POLICY, {"dev-tool", "shipped"}, {"shipped"})
    }
    assert findings["dev-tool"].status is Status.OK
    assert "ADR 0013" in findings["dev-tool"].reason
    assert findings["shipped"].status is Status.FAIL
    assert "runtime closure" in findings["shipped"].reason


def test_strong_copyleft_fails_even_for_dev_tools() -> None:
    (finding,) = evaluate([("gpl-tool", "1", "GPL-3.0-only")], POLICY, {"gpl-tool"}, set())
    assert finding.status is Status.FAIL


def test_unknown_runtime_scope_is_treated_as_runtime() -> None:
    (finding,) = evaluate([("dev-tool", "1", "MPL-2.0")], POLICY, {"dev-tool"}, None)
    assert finding.status is Status.FAIL
