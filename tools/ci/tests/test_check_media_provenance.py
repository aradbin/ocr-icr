import hashlib
import subprocess
from pathlib import Path

import pytest

from check_media_provenance import check, main

PNG = b"\x89PNG\r\n\x1a\nnot-really-an-image"


def _write(root: Path, rel: str, data: bytes = PNG) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _manifest(root: Path, directory: str, body: str) -> None:
    (root / directory).mkdir(parents=True, exist_ok=True)
    (root / directory / "PROVENANCE.toml").write_text(body, encoding="utf-8")


def test_non_media_files_are_ignored(tmp_path: Path) -> None:
    _write(tmp_path, "src/x.py", b"print()")
    assert check(tmp_path, ["src/x.py"]) == []


def test_media_without_manifest_fails(tmp_path: Path) -> None:
    _write(tmp_path, "fixtures/scan.TIF")
    problems = check(tmp_path, ["fixtures/scan.TIF"])
    assert [p.path for p in problems] == ["fixtures/scan.TIF"]
    assert "no PROVENANCE.toml" in problems[0].reason


def test_listed_synthetic_file_passes(tmp_path: Path) -> None:
    digest = _write(tmp_path, "forms/demo/pages/p1.png")
    _manifest(
        tmp_path,
        "forms/demo",
        f'origin = "synthetic"\ngenerator = "synthgen"\n[files]\n"pages/p1.png" = "{digest}"\n',
    )
    assert check(tmp_path, ["forms/demo/pages/p1.png"]) == []


def test_wrong_origin_fails(tmp_path: Path) -> None:
    digest = _write(tmp_path, "d/a.pdf")
    _manifest(
        tmp_path, "d", f'origin = "bank"\ngenerator = "scanner"\n[files]\n"a.pdf" = "{digest}"\n'
    )
    assert "origin" in check(tmp_path, ["d/a.pdf"])[0].reason


def test_missing_generator_fails(tmp_path: Path) -> None:
    digest = _write(tmp_path, "d/a.jpg")
    _manifest(tmp_path, "d", f'origin = "synthetic"\n[files]\n"a.jpg" = "{digest}"\n')
    assert "generator" in check(tmp_path, ["d/a.jpg"])[0].reason


def test_unlisted_file_fails(tmp_path: Path) -> None:
    _write(tmp_path, "d/a.png")
    _manifest(tmp_path, "d", 'origin = "synthetic"\ngenerator = "g"\n[files]\n')
    assert "not listed" in check(tmp_path, ["d/a.png"])[0].reason


def test_swapped_content_fails_hash_check(tmp_path: Path) -> None:
    digest = _write(tmp_path, "d/a.png")
    _manifest(
        tmp_path, "d", f'origin = "synthetic"\ngenerator = "g"\n[files]\n"a.png" = "{digest}"\n'
    )
    _write(tmp_path, "d/a.png", b"a real scan swapped in later")
    assert "SHA-256" in check(tmp_path, ["d/a.png"])[0].reason


def test_malformed_manifest_fails(tmp_path: Path) -> None:
    _write(tmp_path, "d/a.png")
    _manifest(tmp_path, "d", "origin = \n")
    assert "unreadable" in check(tmp_path, ["d/a.png"])[0].reason


def test_main_uses_git_tracked_files(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S607
    _write(tmp_path, "untracked.png")
    assert main(["--root", str(tmp_path)]) == 0
    subprocess.run(["git", "-C", str(tmp_path), "add", "untracked.png"], check=True)  # noqa: S607
    assert main(["--root", str(tmp_path)]) == 1
    assert "without valid provenance" in capsys.readouterr().out
