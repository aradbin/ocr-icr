"""Plain-text summary of a report for terminals and CI logs (aggregates only, no values)."""

from __future__ import annotations

from evalharness.metrics import Group, Rate, Report


def pct(rate: Rate) -> str:
    if rate.value is None:
        return "n/a"
    return f"{rate.value:6.1%} [{rate.ci_low:.1%}, {rate.ci_high:.1%}] (n={rate.n})"


def _row(name: str, g: Group) -> str:
    cer = f"{g.cer:.3f}" if g.cer is not None else "-"
    return (
        f"| {name} | {g.fields} | {pct(g.accuracy)} | {pct(g.automation)} | "
        f"{pct(g.auto_accuracy)} | {cer} |"
    )


def render(report: Report) -> str:
    head = "| Group | Fields | Accuracy | Automation | Auto-accepted accuracy | CER |"
    rule = "|---|---|---|---|---|---|"
    lines = [
        f"# Evaluation: {report.system} on {report.dataset.dataset_id} {report.dataset.version}",
        "",
        f"Items: {report.documents} | provenance: {report.dataset.provenance} | "
        f"splits: {', '.join(report.dataset.splits)} | "
        f"intervals: exact {report.confidence_level:.0%} Clopper-Pearson",
        "",
        *(f"> {w}" for w in report.warnings),
        "",
        head,
        rule,
        _row("**all fields**", report.summary),
        *(_row(f"criticality: {k}", g) for k, g in report.by_criticality.items()),
        *(_row(f"type: {k}", g) for k, g in report.by_field_type.items()),
        "",
        f"Straight-through documents: {pct(report.stp)}",
        "",
        "## Accuracy targets (auto-accepted fields; met only if the lower bound clears the target)",
        "",
        "| Scope | Target | Auto-accepted accuracy | Status |",
        "|---|---|---|---|",
        *(
            f"| {t.scope} | {t.target:.1%} | {pct(t.auto_accuracy)} | {t.status} |"
            for t in report.targets
            if t.scope.startswith("criticality:") or t.status != "no_auto_accepted"
        ),
    ]
    if len(report.by_edge_case) > 1:
        lines += ["", "## By edge case", "", head, rule]
        lines += [_row(k, g) for k, g in report.by_edge_case.items()]
    return "\n".join(lines) + "\n"
