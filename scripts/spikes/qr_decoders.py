"""QR spike for ADR 0025: zxing-cpp vs OpenCV's QR detector on synthetic scans of the demo form.

Development only. OpenCV is used for the comparison in a throwaway environment, never shipped:

    uv run --with "opencv-python-headless==5.1.0.95" python scripts/spikes/qr_decoders.py
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

import numpy as np
from PIL import Image

from ocricr.pipeline.quality import normalize
from synthgen.scan import PROFILES, scan

ROOT = Path(__file__).resolve().parents[2]
PAYLOAD = "DEMOBANK-AOF-1.0.0"


def zxing(gray: np.ndarray) -> str | None:
    import zxingcpp

    results = zxingcpp.read_barcodes(gray, formats=zxingcpp.BarcodeFormat.QRCode)
    return results[0].text if results else None


def opencv(gray: np.ndarray) -> str | None:
    import cv2

    text, _, _ = cv2.QRCodeDetector().detectAndDecode(gray)
    return text or None


def main() -> None:
    template = Image.open(ROOT / "forms/demo-aof/template/page-1.png").convert("L")
    stats: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for profile_name in ("clean", "typical", "harsh"):
        for dpi in (150, 200, 300):
            for seed in range(6):
                profile = replace(PROFILES[profile_name], rotation_sd_deg=3.0)
                result = scan(template, 300, profile, np.random.default_rng(seed), dpi=dpi)
                gray = normalize(np.asarray(result.image.convert("L")), dpi)
                for name, fn in (("zxing-cpp", zxing), ("opencv", opencv)):
                    t = time.perf_counter()
                    text = fn(gray)
                    ms = 1000 * (time.perf_counter() - t)
                    key = f"{profile_name}@{dpi}"
                    stats[name][key].append(1.0 if text == PAYLOAD else 0.0)
                    stats[name]["ms"].append(ms)
    report = {
        name: {k: round(float(np.mean(v)), 2) for k, v in rows.items()}
        for name, rows in stats.items()
    }
    print(json.dumps(report, indent=1))  # noqa: T201 - command-line report


if __name__ == "__main__":
    main()
