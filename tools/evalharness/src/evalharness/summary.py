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
    lines += _alignment(report) + _handling(report)
    return "\n".join(lines) + "\n"


def _alignment(report: Report) -> list[str]:
    a = report.alignment
    if a is None:
        return []
    lines = [
        "",
        "## Alignment (plan §12.1)",
        "",
        f"Identified form pages: {a.identified_pages} | not identified: {a.unidentified_pages}",
        "",
        "| Scope | Automatic alignment passed the gate |",
        "|---|---|",
        f"| **all pages** | {pct(a.automatic)} |",
        *(f"| form: {k} | {pct(r)} |" for k, r in a.automatic_by_form.items()),
        *(f"| channel: {k} | {pct(r)} |" for k, r in a.automatic_by_channel.items()),
        "",
        f"Manual alignment: {pct(a.manual)} | not aligned: {pct(a.not_aligned)}",
    ]
    c = a.corner_error
    if c is not None:
        lines += [
            "",
            f"Corner error against the true homography ({c.pages} pages): mean "
            f"{c.mean_mm:.2f} mm, p95 {c.p95_mm:.2f} mm, max {c.max_mm:.2f} mm; "
            f"accepted pages above {c.check_mm:.1f} mm: {c.accepted_above_check}",
        ]
    return lines


def _handling(report: Report) -> list[str]:
    h = report.handling
    if h is None:
        return []
    return [
        "",
        "## Handling time (plan §12.2; active seconds from the review actions)",
        "",
        "| Scope | Count | Median (s) | p90 (s) |",
        "|---|---|---|---|",
        f"| **per document** | {h.per_document.count} | {h.per_document.median_s:.1f} | "
        f"{h.per_document.p90_s:.1f} |",
        *(
            f"| per field: {k} | {v.count} | {v.median_s:.1f} | {v.p90_s:.1f} |"
            for k, v in h.per_field_by_type.items()
        ),
        "",
        "Review actions: "
        + ", ".join(f"{k} {v}" for k, v in h.actions.items())
        + f" | without a duration: {h.untimed_actions}. "
        "Supervisors' exception handling is not part of the document result.",
    ]
