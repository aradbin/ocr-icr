"""Registration spike for ADR 0024: feature-based fallback (forms without corner marks).

scikit-image (ORB + RANSAC) vs OpenCV (ORB + findHomography) on synthetic scans of the demo form
with its corner marks erased. Ground truth: synthgen's applied transform. Development only; both
libraries come from a throwaway environment:

    uv run --with "scikit-image==0.26.0" --with "opencv-python-headless==5.1.0.95" \\
        python scripts/spikes/registration_features.py
"""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
from PIL import Image

from ocricr.pipeline.quality import normalize
from synthgen.scan import PROFILES, scan

ROOT = Path(__file__).resolve().parents[2]
WORK_DPI = 100.0


def erase_marks(image: Image.Image) -> Image.Image:
    a = np.asarray(image).copy()
    px = lambda mm: round(mm * 300 / 25.4)  # noqa: E731
    for x, y in ((6, 6), (198, 6), (6, 285), (198, 285)):
        a[px(y) - 2 : px(y + 6) + 2, px(x) - 2 : px(x + 6) + 2] = 255
    return Image.fromarray(a)


def small(gray: np.ndarray, dpi: float) -> np.ndarray:
    h, w = gray.shape
    f = WORK_DPI / dpi
    return np.asarray(
        Image.fromarray(gray).resize((round(w * f), round(h * f)), Image.Resampling.BOX)
    )


def skimage_h(tpl: np.ndarray, scn: np.ndarray) -> np.ndarray | None:
    from skimage.feature import ORB, match_descriptors
    from skimage.measure import ransac
    from skimage.transform import ProjectiveTransform

    keys = []
    for img in (tpl, scn):
        orb = ORB(n_keypoints=1500, fast_threshold=0.05)
        orb.detect_and_extract(img.astype(np.float64) / 255.0)
        keys.append((orb.keypoints[:, ::-1], orb.descriptors))  # (row, col) -> (x, y)
    matches = match_descriptors(keys[0][1], keys[1][1], cross_check=True, max_ratio=0.8)
    if len(matches) < 8:
        return None
    src, dst = keys[0][0][matches[:, 0]], keys[1][0][matches[:, 1]]
    model, _inliers = ransac(
        (src, dst),
        ProjectiveTransform,
        min_samples=4,
        residual_threshold=2.0,
        max_trials=2000,
        rng=0,
    )
    return None if model is None else model.params


def opencv_h(tpl: np.ndarray, scn: np.ndarray) -> np.ndarray | None:
    import cv2

    orb = cv2.ORB_create(nfeatures=1500)
    k1, d1 = orb.detectAndCompute(tpl, None)
    k2, d2 = orb.detectAndCompute(scn, None)
    if d1 is None or d2 is None:
        return None
    matches = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(d1, d2)
    if len(matches) < 8:
        return None
    src = np.float32([k1[m.queryIdx].pt for m in matches])
    dst = np.float32([k2[m.trainIdx].pt for m in matches])
    h, _ = cv2.findHomography(src, dst, cv2.RANSAC, 2.0)
    return h


def corner_error_mm(h_small: np.ndarray, truth_px: np.ndarray, dpi: float) -> float:
    """Max error at the page corners, in mm, of a template(100 DPI) -> scan(100 DPI) homography."""
    worst = 0.0
    for x_mm, y_mm in ((0, 0), (210, 0), (0, 297), (210, 297)):
        t = np.array([x_mm * WORK_DPI / 25.4, y_mm * WORK_DPI / 25.4, 1.0])
        p = h_small @ t
        est = p[:2] / p[2] * dpi / WORK_DPI
        q = truth_px @ np.array([x_mm * 300 / 25.4, y_mm * 300 / 25.4, 1.0])
        true = q[:2] / q[2]
        worst = max(worst, float(np.hypot(*(est - true))) * 25.4 / dpi)
    return worst


def main() -> None:
    results: dict[str, dict[str, list[float]]] = {"skimage": {}, "opencv": {}}
    for page in (1, 2):
        path = ROOT / f"forms/demo-aof/template/page-{page}.png"
        template = erase_marks(Image.open(path).convert("L"))
        tpl_small = small(normalize(np.asarray(template), 300), 300)
        for profile_name in ("typical", "harsh"):
            for seed in range(6):
                profile = replace(PROFILES[profile_name], rotation_sd_deg=4.0)
                dpi = 300 if seed % 2 == 0 else 200
                r = scan(template, 300, profile, np.random.default_rng(seed + 10 * page), dpi=dpi)
                scn = small(normalize(np.asarray(r.image.convert("L")), dpi), dpi)
                for name, fn in (("skimage", skimage_h), ("opencv", opencv_h)):
                    t = time.perf_counter()
                    h = fn(tpl_small, scn)
                    ms = 1000 * (time.perf_counter() - t)
                    err = 99.0 if h is None else corner_error_mm(h, r.matrix, dpi)
                    row = results[name].setdefault(profile_name, [])
                    row.append(err)
                    results[name].setdefault("ms", []).append(ms)
    report = {
        name: {
            key: (
                {
                    "ok_under_1mm": sum(e < 1.0 for e in v),
                    "n": len(v),
                    "median_mm": round(float(np.median(v)), 2),
                    "max_mm": round(float(np.max(v)), 2),
                }
                if key != "ms"
                else round(float(np.median(v)), 0)
            )
            for key, v in rows.items()
        }
        for name, rows in results.items()
    }
    print(json.dumps(report, indent=1))  # noqa: T201 - command-line report


if __name__ == "__main__":
    main()
