"""Compare two reports (e.g. current model vs candidate), as the Phase 4 promotion gate will.

A **regression** is a drop in a critical field's (or criticality level's) accuracy or
auto-accepted accuracy whose 95% intervals don't overlap. Drops that are within the noise are
listed as "lower, not significant" so they stay visible.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from evalharness.metrics import Group, Rate, Report

type Verdict = Literal["regression", "lower_not_significant", "same_or_better", "improvement"]


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: str
    metric: str
    base: Rate
    candidate: Rate
    delta: float | None
    verdict: Verdict


class Diff(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base_system: str
    candidate_system: str
    same_dataset: bool
    changes: list[Change]
    regressions: list[str]


def _verdict(base: Rate, candidate: Rate) -> tuple[float | None, Verdict]:
    if base.value is None or candidate.value is None:
        return None, "same_or_better"
    delta = candidate.value - base.value
    if candidate.ci_high < base.ci_low:
        return delta, "regression"
    if candidate.ci_low > base.ci_high:
        return delta, "improvement"
    return delta, "lower_not_significant" if delta < 0 else "same_or_better"


def _compare(scope: str, base: Group, candidate: Group, critical: bool) -> list[Change]:
    out = []
    for metric in ("accuracy", "automation", "auto_accuracy"):
        b, c = getattr(base, metric), getattr(candidate, metric)
        delta, verdict = _verdict(b, c)
        if metric == "automation" and verdict == "regression" and not critical:
            verdict = "lower_not_significant"  # automation loss alone is not a quality regression
        out.append(
            Change(scope=scope, metric=metric, base=b, candidate=c, delta=delta, verdict=verdict)
        )
    return out


def diff(base: Report, candidate: Report) -> Diff:
    changes = _compare("all fields", base.summary, candidate.summary, critical=False)
    for level, group in base.by_criticality.items():
        if level in candidate.by_criticality:
            changes += _compare(
                f"criticality:{level}",
                group,
                candidate.by_criticality[level],
                critical=level == "critical",
            )
    critical_fields = {
        t.scope.removeprefix("field:")
        for t in base.targets
        if t.scope.startswith("field:") and t.target >= _critical_target(base)
    }
    for name, group in base.by_field.items():
        if name in candidate.by_field:
            changes += _compare(
                f"field:{name}", group, candidate.by_field[name], critical=name in critical_fields
            )
    regressions = [
        f"{c.scope} {c.metric}"
        for c in changes
        if c.verdict == "regression"
        and c.metric != "automation"
        and (
            c.scope.startswith("criticality:critical")
            or c.scope.removeprefix("field:") in critical_fields
        )
    ]
    return Diff(
        base_system=base.system,
        candidate_system=candidate.system,
        same_dataset=base.dataset == candidate.dataset,
        changes=changes,
        regressions=regressions,
    )


def _critical_target(report: Report) -> float:
    for t in report.targets:
        if t.scope == "criticality:critical":
            return t.target
    return 2.0  # no critical level: nothing counts as critical


def render_diff(d: Diff) -> str:
    def pct(r: Rate) -> str:
        return "n/a" if r.value is None else f"{r.value:.1%} [{r.ci_low:.1%}, {r.ci_high:.1%}]"

    lines = [
        f"# Diff: {d.candidate_system} vs {d.base_system}",
        "",
        "" if d.same_dataset else "> Different datasets: comparison is not like-for-like.",
        f"**Critical regressions: {len(d.regressions)}**"
        + ("" if not d.regressions else " - " + ", ".join(d.regressions)),
        "",
        "| Scope | Metric | Base | Candidate | Change | Verdict |",
        "|---|---|---|---|---|---|",
    ]
    for c in d.changes:
        if c.verdict == "same_or_better" and c.scope.startswith("field:"):
            continue  # keep the table readable: unchanged fields are in diff.json
        delta = "n/a" if c.delta is None else f"{c.delta:+.1%}"
        lines.append(
            f"| {c.scope} | {c.metric} | {pct(c.base)} | {pct(c.candidate)} | {delta} | "
            f"{c.verdict.replace('_', ' ')} |"
        )
    return "\n".join(lines) + "\n"
