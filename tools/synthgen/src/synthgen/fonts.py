"""Registry of the bundled OFL fonts (``assets/fonts/FONTS.toml``), hash-checked before use."""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

from PIL import ImageFont

REPO_ROOT = Path(__file__).resolve().parents[4]
FONTS_DIR = REPO_ROOT / "assets" / "fonts"

type FontRole = Literal["printed", "handwriting_latin", "handwriting_bengali"]


class FontIntegrityError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class FontSpec:
    key: str
    family: str
    path: Path
    role: FontRole
    sha256: str


@cache
def registry(fonts_dir: Path = FONTS_DIR) -> dict[str, FontSpec]:
    data = tomllib.loads((fonts_dir / "FONTS.toml").read_text(encoding="utf-8"))
    specs: dict[str, FontSpec] = {}
    for key, entry in data["fonts"].items():
        path = fonts_dir / entry["file"]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != entry["sha256"]:
            raise FontIntegrityError(f"font {key} does not match its recorded SHA-256")
        if entry["license"] != "OFL-1.1" or not (path.parent / "OFL.txt").is_file():
            raise FontIntegrityError(f"font {key} lacks its OFL license file")
        specs[key] = FontSpec(key, entry["family"], path, entry["role"], digest)
    return specs


def by_role(role: FontRole) -> list[FontSpec]:
    return sorted((s for s in registry().values() if s.role == role), key=lambda s: s.key)


@cache
def load(key: str, size_px: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(registry()[key].path), size_px)
