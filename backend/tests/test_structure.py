"""Guards the module layout from BUILD_PLAN §2.1 and ADR 0002 against drift."""

import importlib
import tomllib
from pathlib import Path

import pytest

import ocricr

FEATURE_MODULES = (
    "ingestion",
    "pipeline",
    "recognition",
    "validation",
    "review",
    "export",
    "admin",
    "ml",
)
ENTRY_POINTS = ("api", "worker")
REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("name", ["core", *FEATURE_MODULES, *ENTRY_POINTS])
def test_module_importable_and_documented(name: str) -> None:
    module = importlib.import_module(f"ocricr.{name}")
    assert module.__doc__, f"ocricr.{name} needs a docstring describing its responsibility"


@pytest.mark.parametrize("name", FEATURE_MODULES)
def test_feature_module_has_public_api(name: str) -> None:
    importlib.import_module(f"ocricr.{name}.api")


def test_package_root_has_no_unexpected_modules() -> None:
    root = Path(ocricr.__file__).parent
    found = {p.name for p in root.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
    assert found == {"core", *FEATURE_MODULES, *ENTRY_POINTS}, (
        "New top-level modules need an ADR and an import-linter contract update"
    )


def test_import_contracts_cover_every_feature_module() -> None:
    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = config["tool"]["importlinter"]["contracts"]
    independence = next(c for c in contracts if c["type"] == "independence")
    assert set(independence["modules"]) == {f"ocricr.{m}" for m in FEATURE_MODULES}
