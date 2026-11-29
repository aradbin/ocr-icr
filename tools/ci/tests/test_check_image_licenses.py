import json
from pathlib import Path

from check_image_licenses import locked_versions, main, problems

ROOT = Path(__file__).resolve().parents[3]
LOCKED = locked_versions(ROOT / "uv.lock")


def sbom(*artifacts: tuple[str, str, str]) -> dict[str, object]:
    return {
        "source": {"name": "ocricr-test"},
        "artifacts": [{"type": t, "name": n, "version": v} for t, n, v in artifacts],
    }


def test_the_approved_base_and_locked_packages_pass() -> None:
    image = sbom(
        ("deb", "libc6", "2.41-12+deb13u5"),
        ("deb", "netbase", "6.5"),
        ("binary", "python", "3.13.14"),
        ("binary", "Simple Launcher", "1.1.0.14"),
        ("python", "pillow", LOCKED["pillow"]),
        ("python", "pydantic_core", LOCKED["pydantic-core"]),
    )
    assert problems(image, LOCKED) == []


def test_anything_unreviewed_fails() -> None:
    image = sbom(
        ("deb", "libreadline8t64", "8.2-6"),
        ("deb", "bash", "5.2"),
        ("binary", "python", "3.13.5"),
        ("python", "pip", "26.1.2"),
        ("python", "pillow", "0.0.1"),
        ("python", "not-in-the-lock", "1.0"),
        ("apk", "musl", "1.2"),
    )
    found = problems(image, LOCKED)
    assert len(found) == 7
    assert any("libreadline8t64" in p for p in found)
    assert any("pip must not ship" in p for p in found)
    assert any("pillow 0.0.1" in p for p in found)


def test_main_reports_each_image(tmp_path: Path) -> None:
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(sbom(("deb", "zlib1g", "1:1.3"))), encoding="utf-8")
    bad.write_text(json.dumps(sbom(("deb", "coreutils", "9.7"))), encoding="utf-8")
    assert main([str(good)]) == 0
    assert main([str(good), str(bad)]) == 1
