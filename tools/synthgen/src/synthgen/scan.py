"""Scanner simulation: geometry (skew, shift, scale, perspective, resolution) and image damage
(paper tone, uneven light, blur, noise, JPEG artefacts, ADF streaks, specks).

Every page gets a homography from template millimetres to final image pixels, so ground-truth field
locations stay exact after the damage.
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

from synthgen.geometry import Matrix


@dataclass(frozen=True, slots=True)
class ScanProfile:
    name: str
    rotation_sd_deg: float
    shift_mm: float
    scale_sd: float
    perspective: float
    """Maximum perspective term (keystone) per 1000 px."""
    dpi_choices: tuple[int, ...]
    dpi_weights: tuple[float, ...]
    blur_max: float
    noise_max: float
    jpeg_quality: tuple[int, int] | None
    illumination: float
    """Maximum brightness change across the page, share of full range."""
    streak_rate: float
    speck_rate: float
    paper: tuple[int, int]
    """Range of paper brightness."""


PROFILES: dict[str, ScanProfile] = {
    "none": ScanProfile("none", 0, 0, 0, 0, (300,), (1.0,), 0, 0, None, 0, 0, 0, (255, 255)),
    "clean": ScanProfile(
        "clean", 0.3, 1.0, 0.002, 0.0, (300,), (1.0,), 0.4, 2.0, None, 0.03, 0.0, 0.0, (240, 255)
    ),
    "typical": ScanProfile(
        "typical",
        1.0,
        3.0,
        0.006,
        0.002,
        (300, 200, 400),
        (0.8, 0.1, 0.1),
        1.0,
        5.0,
        (85, 98),
        0.08,
        0.03,
        0.1,
        (225, 250),
    ),
    "harsh": ScanProfile(
        "harsh",
        2.5,
        6.0,
        0.015,
        0.006,
        (300, 200, 150),
        (0.6, 0.3, 0.1),
        1.8,
        10.0,
        (45, 90),
        0.18,
        0.2,
        0.4,
        (200, 240),
    ),
}


@dataclass(frozen=True, slots=True)
class ScanResult:
    image: Image.Image
    matrix: Matrix
    """Maps source-image pixels to scanned-image pixels."""
    dpi: int
    skew_degrees: float
    """Rotation applied, degrees, positive = clockwise on screen."""
    blur: float
    params: dict[str, Any]
    encoded: bytes
    """The file a scanner would deliver: JPEG when the profile compresses, else PNG."""
    suffix: str


def _geometry(
    size: tuple[int, int],
    dpi_scale: float,
    profile: ScanProfile,
    rng: np.random.Generator,
    source_dpi: int,
) -> tuple[Matrix, dict[str, Any]]:
    w, h = size
    angle = float(rng.normal(0, profile.rotation_sd_deg)) if profile.rotation_sd_deg else 0.0
    scale = (1.0 + float(rng.normal(0, profile.scale_sd))) * dpi_scale
    shift_px = profile.shift_mm * source_dpi / 25.4 * dpi_scale
    dx, dy = (
        (float(v) for v in rng.uniform(-shift_px, shift_px, size=2)) if shift_px else (0.0, 0.0)
    )
    px, py = (
        (float(v) for v in rng.uniform(-profile.perspective, profile.perspective, size=2) / 1000)
        if profile.perspective
        else (0.0, 0.0)
    )
    theta = math.radians(angle)
    cos, sin = math.cos(theta), math.sin(theta)
    out_w, out_h = w * dpi_scale, h * dpi_scale
    to_origin = np.array([[1, 0, -w / 2], [0, 1, -h / 2], [0, 0, 1]], dtype=np.float64)
    keystone = np.array([[1, 0, 0], [0, 1, 0], [px, py, 1]], dtype=np.float64)
    rotate_scale = np.array(
        [[scale * cos, -scale * sin, 0], [scale * sin, scale * cos, 0], [0, 0, 1]]
    )
    back = np.array([[1, 0, out_w / 2 + dx], [0, 1, out_h / 2 + dy], [0, 0, 1]], dtype=np.float64)
    matrix = back @ rotate_scale @ keystone @ to_origin
    return matrix, {
        "rotation_deg": angle,
        "scale": scale / dpi_scale,
        "shift_x_px": dx,
        "shift_y_px": dy,
        "keystone_x": px,
        "keystone_y": py,
    }


def choose_dpi(profile: ScanProfile, rng: np.random.Generator) -> int:
    """Scanner resolution for one document (a scanner uses one setting per batch)."""
    return int(rng.choice(profile.dpi_choices, p=profile.dpi_weights))


def scan(
    image: Image.Image,
    source_dpi: int,
    profile: ScanProfile,
    rng: np.random.Generator,
    dpi: int | None = None,
) -> ScanResult:
    """Simulate scanning ``image`` (rendered at ``source_dpi``) at ``dpi`` (default: random)."""
    dpi = choose_dpi(profile, rng) if dpi is None else dpi
    matrix, params = _geometry(image.size, dpi / source_dpi, profile, rng, source_dpi)
    out_size = (round(image.width * dpi / source_dpi), round(image.height * dpi / source_dpi))
    paper = int(rng.integers(profile.paper[0], profile.paper[1] + 1))
    if np.allclose(matrix, np.eye(3)) and out_size == image.size:
        warped = image.copy()
    else:
        inverse = np.linalg.inv(matrix)
        inverse = inverse / inverse[2, 2]
        warped = image.transform(
            out_size,
            Image.Transform.PERSPECTIVE,
            tuple(float(v) for v in inverse.ravel()[:8]),
            resample=Image.Resampling.BICUBIC,
            fillcolor=255,
        )
    pixels = np.asarray(warped, dtype=np.float32) * np.float32(paper / 255.0)
    if profile.illumination:
        gx, gy = (float(v) for v in rng.uniform(-profile.illumination, profile.illumination, 2))
        ys, xs = np.ogrid[0 : out_size[1], 0 : out_size[0]]
        light = 1 + gx * (xs / out_size[0] - 0.5) + gy * (ys / out_size[1] - 0.5)
        pixels = pixels * light.astype(np.float32)
    streaks: list[int] = []
    if profile.streak_rate and rng.random() < profile.streak_rate:
        for _ in range(int(rng.integers(1, 4))):
            x = int(rng.integers(0, out_size[0] - 3))
            width = int(rng.integers(1, 4))
            pixels[:, x : x + width] *= float(rng.uniform(0.55, 0.9))
            streaks.append(x)
    blur = float(rng.uniform(0, profile.blur_max)) if profile.blur_max else 0.0
    noise = float(rng.uniform(0, profile.noise_max)) if profile.noise_max else 0.0
    if noise:
        pixels = pixels + rng.standard_normal(size=pixels.shape, dtype=np.float32) * noise
    specks = 0
    if profile.speck_rate and rng.random() < profile.speck_rate:
        specks = int(rng.integers(50, 600))
        ys = rng.integers(0, out_size[1], specks)
        xs = rng.integers(0, out_size[0], specks)
        pixels[ys, xs] = rng.uniform(0, 80, specks)
    result = Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8), mode="L")
    if blur > 0.05:
        result = result.filter(ImageFilter.GaussianBlur(blur))
    quality = None
    buffer = io.BytesIO()
    if profile.jpeg_quality:
        quality = int(rng.integers(profile.jpeg_quality[0], profile.jpeg_quality[1] + 1))
        result.save(buffer, format="JPEG", quality=quality, dpi=(dpi, dpi))
        result = Image.open(io.BytesIO(buffer.getvalue())).convert("L")
        suffix = ".jpg"
    else:
        result.save(buffer, format="PNG", dpi=(dpi, dpi), compress_level=3)
        suffix = ".png"
    params.update(
        {
            "profile": profile.name,
            "dpi": dpi,
            "paper": paper,
            "blur_sigma": blur,
            "noise_sigma": noise,
            "jpeg_quality": quality,
            "streak_columns": streaks,
            "specks": specks,
        }
    )
    return ScanResult(
        result, matrix, dpi, params["rotation_deg"], blur, params, buffer.getvalue(), suffix
    )
