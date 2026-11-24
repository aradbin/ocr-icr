"""Calibration and risk-coverage: is the confidence trustworthy, and how much can be automated at
a given accuracy target? (BUILD_PLAN §3 "accuracy target drives automation"; §8 ECE.)"""

from __future__ import annotations

from collections.abc import Sequence

from evalharness.data import FieldRecord
from evalharness.stats import clopper_pearson

type Scored = list[tuple[float, bool]]


def scored(records: Sequence[FieldRecord]) -> Scored:
    """(confidence, correct) for fields that have a prediction and a confidence."""
    return [(r.confidence, r.correct) for r in records if r.predicted and r.confidence is not None]


def reliability(points: Scored, bins: int = 10) -> list[tuple[float, float, int, float, float]]:
    """Equal-width bins: (low, high, count, mean confidence, accuracy); empty bins omitted."""
    out = []
    for b in range(bins):
        low, high = b / bins, (b + 1) / bins
        members = [(c, ok) for c, ok in points if low <= c < high or (b == bins - 1 and c == 1.0)]
        if members:
            mean_conf = sum(c for c, _ in members) / len(members)
            accuracy = sum(ok for _, ok in members) / len(members)
            out.append((low, high, len(members), mean_conf, accuracy))
    return out


def expected_calibration_error(points: Scored, bins: int = 10) -> float | None:
    """Count-weighted mean |accuracy - confidence| over bins."""
    if not points:
        return None
    total = len(points)
    return sum(n / total * abs(acc - conf) for _, _, n, conf, acc in reliability(points, bins))


def risk_coverage(points: Scored, max_points: int = 200) -> list[tuple[float, float, float]]:
    """Accepting every field with confidence >= t: (t, coverage, accuracy of accepted), from the
    strictest threshold to accepting everything. Ties in confidence are accepted together."""
    ordered = sorted(points, key=lambda p: -p[0])
    curve = []
    correct = 0
    for i, (conf, ok) in enumerate(ordered, start=1):
        correct += ok
        if i == len(ordered) or ordered[i][0] != conf:
            curve.append((conf, i / len(ordered), correct / i))
    if len(curve) > max_points:
        step = len(curve) / max_points
        curve = [curve[int(k * step)] for k in range(max_points - 1)] + [curve[-1]]
    return curve


def aurc(points: Scored) -> float | None:
    """Area under the risk (1 - accuracy) vs coverage curve: lower is better."""
    if not points:
        return None
    ordered = sorted(points, key=lambda p: -p[0])
    risk_sum, errors = 0.0, 0
    for i, (_, ok) in enumerate(ordered, start=1):
        errors += not ok
        risk_sum += errors / i
    return risk_sum / len(ordered)


def threshold_for_target(
    points: Scored, target: float, confidence: float = 0.95, max_candidates: int = 400
) -> tuple[float, float, int, int] | None:
    """Lowest confidence threshold whose accepted fields still meet ``target`` with the interval's
    lower bound: (threshold, coverage, correct, accepted). None if no threshold qualifies.

    This previews Phase 2 threshold derivation; on synthetic data it is illustrative only.
    """
    ordered = sorted(points, key=lambda p: -p[0])
    cuts: list[tuple[float, int, int]] = []  # (threshold, accepted, correct) at each distinct cut
    correct = 0
    for i, (conf, ok) in enumerate(ordered, start=1):
        correct += ok
        if i == len(ordered) or ordered[i][0] != conf:
            cuts.append((conf, i, correct))
    if len(cuts) > max_candidates:  # check an even subset of thresholds; enough for a preview
        step = len(cuts) / max_candidates
        cuts = [cuts[int(k * step)] for k in range(max_candidates - 1)] + [cuts[-1]]
    best = None
    for conf, accepted, right in cuts:
        if right / accepted < target:
            continue  # the lower bound cannot clear the target if the estimate doesn't
        low, _ = clopper_pearson(right, accepted, confidence)
        if low >= target:
            best = (conf, accepted / len(ordered), right, accepted)
    return best
