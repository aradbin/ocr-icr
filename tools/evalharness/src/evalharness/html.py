"""Self-contained HTML report: no external resources (it must open offline inside the bank).

Contains aggregates only, like report.json. Charts are inline SVG with a small hover script; every
chart has a table with the same numbers.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from html import escape
from typing import Literal

from evalharness.metrics import Calibration, Group, Rate, Report, TargetCheck

W, H = 560, 320
LEFT, RIGHT, TOP, BOTTOM = 56, 96, 20, 44

_CSS = """
.viz-root{color-scheme:light;--surface-1:#fcfcfb;--surface-2:#f3f2ef;--text-primary:#0b0b0b;
--text-secondary:#52514e;--text-muted:#76756f;--rule:#e2e1dc;--grid:#ebeae6;--series-1:#2a78d6;
--series-2:#eb6834;--good:#0ca30c;--warning:#fab219;--critical:#d03b3b}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{
color-scheme:dark;--surface-1:#1a1a19;--surface-2:#242422;--text-primary:#f0efec;
--text-secondary:#c3c2b7;--text-muted:#9a998f;--rule:#383835;--grid:#2c2c2a;--series-1:#3987e5;
--series-2:#d95926}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;--surface-1:#1a1a19;--surface-2:#242422;
--text-primary:#f0efec;--text-secondary:#c3c2b7;--text-muted:#9a998f;--rule:#383835;
--grid:#2c2c2a;--series-1:#3987e5;--series-2:#d95926}
html,body{margin:0;background:var(--surface-1)}
.viz-root{background:var(--surface-1);color:var(--text-primary);
font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;max-width:1180px;
margin:0 auto;padding:24px 16px 48px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:32px 0 8px}
.meta{color:var(--text-secondary);margin:0 0 12px}
.note{border-left:3px solid var(--warning);background:var(--surface-2);padding:8px 12px;
margin:8px 0;color:var(--text-primary)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin:16px 0}
.tile{background:var(--surface-2);border-radius:8px;padding:12px 14px}
.tile .k{color:var(--text-secondary);font-size:13px}.tile .v{font-size:28px;font-weight:600;
font-variant-numeric:tabular-nums}.tile .ci{color:var(--text-muted);font-size:12px}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;font-size:13px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--rule);white-space:nowrap}
th{color:var(--text-secondary);font-weight:600}td.n{text-align:right}
.ci{color:var(--text-muted)}
.status{display:inline-flex;gap:6px;align-items:center}
.status i{font-style:normal;display:inline-grid;place-items:center;width:16px;height:16px;
border-radius:50%;color:#fff;font-size:11px;font-weight:700}
.met i{background:var(--good)}.not_met i{background:var(--critical)}
.insufficient_evidence i{background:var(--warning);color:#0b0b0b}
.no_auto_accepted i{background:var(--text-muted)}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
figure{margin:0;background:var(--surface-2);border-radius:8px;padding:12px}
figcaption{font-weight:600;margin-bottom:2px}figcaption span{display:block;font-weight:400;
color:var(--text-secondary);font-size:12px}
.legend{display:flex;gap:16px;font-size:12px;color:var(--text-secondary);margin:6px 0}
.legend b{display:inline-block;width:14px;height:3px;border-radius:2px;vertical-align:middle;
margin-right:6px}
svg{width:100%;height:auto;display:block;overflow:visible}
svg text{fill:var(--text-secondary);font-size:11px}
svg .label{fill:var(--text-primary);font-size:12px}
#tip{position:fixed;pointer-events:none;background:var(--surface-1);color:var(--text-primary);
border:1px solid var(--rule);border-radius:6px;padding:6px 8px;font-size:12px;
box-shadow:0 2px 8px rgba(0,0,0,.15);display:none;white-space:nowrap;z-index:9}
footer{margin-top:32px;color:var(--text-muted);font-size:12px}
"""

_JS = """
(()=>{const tip=document.getElementById('tip');
document.querySelectorAll('svg[data-series]').forEach(svg=>{
const series=JSON.parse(svg.dataset.series),box=JSON.parse(svg.dataset.box);
const cross=svg.querySelector('.cross'),dots=[...svg.querySelectorAll('.hover-dot')];
const overlay=svg.querySelector('.overlay');
overlay.addEventListener('mousemove',ev=>{
const pt=svg.createSVGPoint();pt.x=ev.clientX;pt.y=ev.clientY;
const p=pt.matrixTransform(svg.getScreenCTM().inverse());
const x=box.x0+(p.x-box.left)/(box.width)*(box.x1-box.x0);
let lines=[],px=null;
series.forEach((s,i)=>{if(!s.points.length)return;let best=s.points[0];
for(const q of s.points){if(Math.abs(q[0]-x)<Math.abs(best[0]-x))best=q}
const sx=box.left+(best[0]-box.x0)/(box.x1-box.x0)*box.width;
const sy=box.top+(1-(best[1]-box.y0)/(box.y1-box.y0))*box.height;
dots[i].setAttribute('cx',sx);dots[i].setAttribute('cy',sy);dots[i].style.display='';
px=sx;lines.push((series.length>1?s.name+': ':'')+best[2])});
if(px!==null){cross.setAttribute('x1',px);cross.setAttribute('x2',px);cross.style.display=''}
tip.innerHTML=lines.map(l=>'<div>'+l+'</div>').join('');tip.style.display='block';
const r=tip.getBoundingClientRect();
const left=ev.clientX+14+r.width>innerWidth?ev.clientX-14-r.width:ev.clientX+14;
const top=ev.clientY+14+r.height>innerHeight?ev.clientY-14-r.height:ev.clientY+14;
tip.style.left=Math.max(4,left)+'px';tip.style.top=Math.max(4,top)+'px'});
overlay.addEventListener('mouseleave',()=>{tip.style.display='none';cross.style.display='none';
dots.forEach(d=>d.style.display='none')})})})();
"""

type Point = tuple[float, float, str]
"""(x, y, tooltip text) in data units."""


def _pct(v: float | None, digits: int = 1) -> str:
    return "&ndash;" if v is None else f"{v * 100:.{digits}f}%"


def _rate(r: Rate) -> str:
    if r.value is None:
        return '<span class="ci">no data</span>'
    return f"{_pct(r.value)} <span class='ci'>[{_pct(r.ci_low)}, {_pct(r.ci_high)}] n={r.n}</span>"


def _ticks(low: float, high: float) -> list[float]:
    """Round tick values: the largest step from a nice list giving at least 4 ticks."""
    for step in (0.25, 0.1, 0.05, 0.02, 0.01):
        start = math.ceil(low / step - 1e-9) * step
        ticks = [round(start + i * step, 4) for i in range(int((high - start) / step + 1e-9) + 1)]
        if len(ticks) >= 4:
            return ticks
    return [low, high]


def _spread(labels: list[tuple[float, str]], gap: float = 14.0) -> dict[str, float]:
    """Nudge end-of-line labels apart vertically so they never overlap."""
    placed: dict[str, float] = {}
    last = -1e9
    for y, name in sorted(labels):
        y = max(y, last + gap)
        placed[name] = y
        last = y
    return placed


def line_chart(
    title: str,
    subtitle: str,
    series: Sequence[tuple[str, str, Sequence[Point]]],
    x_label: str,
    y_label: str,
    y_range: tuple[float, float] = (0.0, 1.0),
    diagonal: str | None = None,
    hlines: Sequence[tuple[float, str]] = (),
    markers: bool = False,
) -> str:
    """Line chart on [0, 1] x ``y_range``. ``series``: (name, css colour variable, points)."""
    y0, y1 = y_range
    pw, ph = W - LEFT - RIGHT, H - TOP - BOTTOM

    def sx(x: float) -> float:
        return LEFT + x * pw

    def sy(y: float) -> float:
        return TOP + (1 - (min(max(y, y0), y1) - y0) / (y1 - y0)) * ph

    parts = []
    for y in _ticks(y0, y1):
        parts.append(
            f'<line x1="{LEFT}" x2="{LEFT + pw}" y1="{sy(y):.1f}" y2="{sy(y):.1f}" '
            'stroke="var(--grid)" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{LEFT - 8}" y="{sy(y) + 4:.1f}" text-anchor="end">{_pct(y, 0)}</text>'
        )
    for k in range(5):
        x = k / 4
        parts.append(
            f'<text x="{sx(x):.1f}" y="{TOP + ph + 16}" text-anchor="middle">{_pct(x, 0)}</text>'
        )
    parts.append(
        f'<line x1="{LEFT}" x2="{LEFT + pw}" y1="{TOP + ph}" y2="{TOP + ph}" '
        'stroke="var(--text-muted)" stroke-width="1"/>'
    )
    parts.append(
        f'<text x="{LEFT + pw / 2}" y="{H - 6}" text-anchor="middle">{escape(x_label)}</text>'
    )
    parts.append(
        f'<text transform="translate(14 {TOP + ph / 2}) rotate(-90)" '
        f'text-anchor="middle">{escape(y_label)}</text>'
    )
    if diagonal:
        lo = max(y0, 0.0)
        parts.append(
            f'<line x1="{sx(lo):.1f}" y1="{sy(lo):.1f}" x2="{sx(1):.1f}" y2="{sy(1):.1f}" '
            'stroke="var(--text-muted)" stroke-width="1.5" stroke-dasharray="4 4"/>'
        )
        parts.append(f'<text x="{sx(1) + 6:.1f}" y="{sy(1) + 4:.1f}">{escape(diagonal)}</text>')
    for value, label in hlines:
        if y0 <= value <= y1:
            parts.append(
                f'<line x1="{LEFT}" x2="{LEFT + pw}" y1="{sy(value):.1f}" y2="{sy(value):.1f}" '
                'stroke="var(--text-muted)" stroke-width="1.5" stroke-dasharray="4 4"/>'
            )
            parts.append(
                f'<text x="{LEFT + pw + 6}" y="{sy(value) + 4:.1f}">{escape(label)}</text>'
            )
    ends = [(sy(p[-1][1]), name) for name, _, p in series if p]
    end_labels = _spread(ends) if len(series) > 1 else {}
    for name, colour, points in series:
        if not points:
            continue
        path = " ".join(
            f"{'M' if i == 0 else 'L'}{sx(x):.1f},{sy(y):.1f}" for i, (x, y, _) in enumerate(points)
        )
        parts.append(
            f'<path d="{path}" fill="none" stroke="var({colour})" stroke-width="2" '
            'stroke-linejoin="round" stroke-linecap="round"/>'
        )
        if markers:
            parts.extend(
                f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="4" fill="var({colour})" '
                'stroke="var(--surface-2)" stroke-width="2"/>'
                for x, y, _ in points
            )
        if name in end_labels:
            parts.append(
                f'<text class="label" x="{sx(points[-1][0]) + 8:.1f}" '
                f'y="{end_labels[name] + 4:.1f}">{escape(name)}</text>'
            )
    parts.append(
        f'<line class="cross" x1="0" x2="0" y1="{TOP}" y2="{TOP + ph}" stroke="var(--text-muted)" '
        'stroke-width="1" style="display:none"/>'
    )
    for _, colour, _ in series:
        parts.append(
            f'<circle class="hover-dot" r="5" fill="var({colour})" stroke="var(--surface-2)" '
            'stroke-width="2" style="display:none"/>'
        )
    parts.append(
        f'<rect class="overlay" x="{LEFT}" y="{TOP}" width="{pw}" height="{ph}" '
        'fill="transparent"/>'
    )
    data = json.dumps([{"name": n, "points": [[x, y, t] for x, y, t in p]} for n, _, p in series])
    box = json.dumps(
        {"left": LEFT, "top": TOP, "width": pw, "height": ph, "x0": 0, "x1": 1, "y0": y0, "y1": y1}
    )
    legend = ""
    if len(series) > 1:
        legend = (
            '<div class="legend">'
            + "".join(
                f'<span><b style="background:var({c})"></b>{escape(n)}</span>' for n, c, _ in series
            )
            + "</div>"
        )
    return (
        f"<figure><figcaption>{escape(title)}<span>{escape(subtitle)}</span></figcaption>{legend}"
        f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{escape(title)}" '
        f"data-series='{escape(data, quote=True)}' data-box='{escape(box, quote=True)}'>"
        + "".join(parts)
        + "</svg></figure>"
    )


def _reliability_chart(c: Calibration) -> str:
    points = [
        (
            b.mean_confidence,
            b.accuracy,
            f"confidence {_pct(b.low, 0)}&ndash;{_pct(b.high, 0)}: accuracy {_pct(b.accuracy)} "
            f"(mean confidence {_pct(b.mean_confidence)}, n={b.count})",
        )
        for b in c.reliability
    ]
    ece = "n/a" if c.ece is None else f"{c.ece:.3f}"
    return line_chart(
        "Reliability: all fields",
        f"Accuracy in each confidence bin. On the dashed line, confidence is honest. ECE {ece}.",
        [("all fields", "--series-1", points)],
        "Predicted confidence",
        "Observed accuracy",
        diagonal="perfect",
        markers=True,
    )


def _coverage_chart(report: Report) -> str:
    series = []
    lines: list[tuple[float, str]] = []
    lowest = 1.0
    for level, colour in (("critical", "--series-1"), ("standard", "--series-2")):
        c = report.calibration.get(level)
        if c is None:
            continue
        pts = [
            (
                p.coverage,
                p.accuracy,
                f"accept confidence ≥ {p.threshold:.3f}: automation {_pct(p.coverage)}, "
                f"accuracy {_pct(p.accuracy, 2)}",
            )
            for p in c.risk_coverage
        ]
        if pts:
            lowest = min(lowest, min(y for _, y, _ in pts))
        series.append((level, colour, pts))
        if c.operating_point:
            lines.append(
                (c.operating_point.target, f"{level} target {_pct(c.operating_point.target)}")
            )
    y_floor = max(0.0, min(0.9, int(lowest * 20) / 20))
    return line_chart(
        "Accuracy vs automation",
        "Lower the confidence threshold to automate more; accuracy of accepted fields falls.",
        series,
        "Automation (share of fields auto-accepted)",
        "Accuracy of auto-accepted",
        y_range=(y_floor, 1.0),
        hlines=lines,
    )


def _group_table(title: str, groups: dict[str, Group], first: str) -> str:
    rows = "".join(
        f"<tr><td>{escape(k)}</td><td class='n'>{g.fields}</td><td>{_rate(g.accuracy)}</td>"
        f"<td>{_rate(g.automation)}</td><td>{_rate(g.auto_accuracy)}</td>"
        f"<td class='n'>{'&ndash;' if g.cer is None else f'{g.cer:.3f}'}</td></tr>"
        for k, g in groups.items()
    )
    return (
        f"<h2>{escape(title)}</h2><div class='scroll'><table><thead><tr><th>{escape(first)}</th>"
        "<th>Fields</th><th>Accuracy</th><th>Automation</th><th>Auto-accepted accuracy</th>"
        f"<th>CER</th></tr></thead><tbody>{rows}</tbody></table></div>"
    )


_STATUS: dict[str, tuple[str, str]] = {
    "met": ("✓", "met"),
    "not_met": ("✗", "not met"),
    "insufficient_evidence": ("?", "not enough evidence"),
    "no_auto_accepted": ("&ndash;", "nothing auto-accepted"),
}


def _status(status: Literal["met", "not_met", "insufficient_evidence", "no_auto_accepted"]) -> str:
    icon, label = _STATUS[status]
    return f"<span class='status {status}'><i aria-hidden='true'>{icon}</i>{label}</span>"


def _targets(targets: list[TargetCheck]) -> str:
    rows = "".join(
        f"<tr><td>{escape(t.scope)}</td><td class='n'>{_pct(t.target)}</td>"
        f"<td>{_rate(t.auto_accuracy)}</td><td>{_status(t.status)}</td></tr>"
        for t in targets
    )
    return (
        "<h2>Accuracy targets</h2><p class='meta'>Auto-accepted fields only. A target is met only "
        "when the lower bound of the 95% interval clears it.</p><div class='scroll'><table><thead>"
        "<tr><th>Scope</th><th>Target</th><th>Auto-accepted accuracy</th><th>Status</th></tr>"
        f"</thead><tbody>{rows}</tbody></table></div>"
    )


def _calibration_table(report: Report) -> str:
    rows = []
    for scope, c in report.calibration.items():
        op = c.operating_point
        if op is None:
            point = "&ndash;"
        elif op.threshold is None:
            point = f"no threshold meets {_pct(op.target)} yet"
        else:
            point = (
                f"confidence ≥ {op.threshold:.3f} → automation {_pct(op.coverage)}, "
                f"accuracy {_rate(op.accepted_accuracy) if op.accepted_accuracy else '&ndash;'}"
            )
        rows.append(
            f"<tr><td>{escape(scope)}</td><td class='n'>{c.scored_fields}</td>"
            f"<td class='n'>{'&ndash;' if c.ece is None else f'{c.ece:.3f}'}</td>"
            f"<td class='n'>{'&ndash;' if c.aurc is None else f'{c.aurc:.4f}'}</td>"
            f"<td>{point}</td></tr>"
        )
    return (
        "<div class='scroll'><table><thead><tr><th>Scope</th><th>Scored fields</th><th>ECE</th>"
        "<th>AURC</th><th>Lowest threshold meeting the target (lower bound)</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def _timings(report: Report) -> str:
    t = report.timings
    if t is None:
        return "<h2>Processing time</h2><p class='meta'>No stage timings in these predictions.</p>"
    rows = "".join(
        f"<tr><td>{escape(name)}</td><td class='n'>{s.runs}</td><td class='n'>{s.p50_s:.3f}</td>"
        f"<td class='n'>{s.p95_s:.3f}</td></tr>"
        for name, s in t.stages.items()
    )
    return (
        "<h2>Processing time</h2><p class='meta'>Measured where the predictions were produced; "
        "only numbers from the reference hardware count against the budgets.</p>"
        f"<p>Per document: p50 {t.document_p50_s:.2f} s, p95 {t.document_p95_s:.2f} s · "
        f"{t.pages_per_hour_single_worker:,.0f} pages/hour per worker · {t.pages} pages</p>"
        "<div class='scroll'><table><thead><tr><th>Stage</th><th>Runs</th><th>p50 (s)</th>"
        f"<th>p95 (s)</th></tr></thead><tbody>{rows}</tbody></table></div>"
    )


def _alignment(report: Report) -> str:
    a = report.alignment
    if a is None:
        return ""
    rows = "".join(
        f"<tr><td>{escape(k)}</td><td class='n'>{_pct(r.value)}</td>"
        f"<td class='n'>{_pct(r.ci_low)}&ndash;{_pct(r.ci_high)}</td><td class='n'>{r.n}</td></tr>"
        for k, r in [("all pages", a.automatic)]
        + [(f"form {k}", r) for k, r in a.automatic_by_form.items()]
        + [(f"channel {k}", r) for k, r in a.automatic_by_channel.items()]
    )
    corner = ""
    if a.corner_error is not None:
        c = a.corner_error
        corner = (
            f"<p>Corner error against the true homography ({c.pages} pages): mean "
            f"{c.mean_mm:.2f} mm, p95 {c.p95_mm:.2f} mm, max {c.max_mm:.2f} mm · accepted pages "
            f"above {c.check_mm:.1f} mm: {c.accepted_above_check}</p>"
        )
    return (
        "<h2>Alignment</h2><p class='meta'>Identified form pages whose automatic alignment passed "
        f"the quality gate. {a.identified_pages} identified, {a.unidentified_pages} not "
        f"identified; manual {_pct(a.manual.value)}, not aligned {_pct(a.not_aligned.value)}.</p>"
        "<div class='scroll'><table><thead><tr><th>Scope</th><th>Automatic</th><th>95% interval"
        f"</th><th>Pages</th></tr></thead><tbody>{rows}</tbody></table></div>{corner}"
    )


def _handling(report: Report) -> str:
    h = report.handling
    if h is None:
        return ""
    rows = "".join(
        f"<tr><td>{escape(k)}</td><td class='n'>{v.count}</td><td class='n'>{v.median_s:.1f}</td>"
        f"<td class='n'>{v.p90_s:.1f}</td></tr>"
        for k, v in [("per document", h.per_document)]
        + [(f"per field: {k}", v) for k, v in h.per_field_by_type.items()]
    )
    return (
        "<h2>Handling time</h2><p class='meta'>Active seconds from the review actions (both keys, "
        "adjudication, corrections). Supervisors' exception handling is not included; "
        f"{h.untimed_actions} action(s) without a duration.</p><div class='scroll'><table><thead>"
        "<tr><th>Scope</th><th>Count</th><th>Median (s)</th><th>p90 (s)</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>"
    )


def _tile(label: str, rate: Rate) -> str:
    return (
        f"<div class='tile'><div class='k'>{escape(label)}</div>"
        f"<div class='v'>{_pct(rate.value)}</div><div class='ci'>95% interval "
        f"{_pct(rate.ci_low)}&ndash;{_pct(rate.ci_high)} · n={rate.n}</div></div>"
    )


def render_html(report: Report) -> str:
    d, s = report.dataset, report.summary
    notes = "".join(f"<div class='note'>{escape(w)}</div>" for w in report.warnings)
    created = f" · {report.created_at:%Y-%m-%d %H:%M} UTC" if report.created_at else ""
    calib = report.calibration.get("all")
    body = (
        f"<h1>Evaluation: {escape(report.system)}</h1>"
        f"<p class='meta'>{escape(d.dataset_id)} {escape(d.version)} · {d.provenance} · "
        f"{report.documents} documents · splits {escape(', '.join(d.splits))} · "
        f"forms {escape(', '.join(report.forms))}{created}</p>{notes}"
        "<div class='tiles'>"
        + _tile("Field accuracy", s.accuracy)
        + _tile("Automation", s.automation)
        + _tile("Auto-accepted accuracy", s.auto_accuracy)
        + _tile("Straight-through documents", report.stp)
        + "</div>"
        + _targets(report.targets)
        + "<h2>Confidence and automation</h2><div class='charts'>"
        + (_reliability_chart(calib) if calib else "")
        + _coverage_chart(report)
        + "</div>"
        + _calibration_table(report)
        + _group_table("By criticality", report.by_criticality, "Criticality")
        + _group_table("By field type", report.by_field_type, "Field type")
        + _group_table("By field", report.by_field, "Field")
        + (
            _group_table("By edge case", report.by_edge_case, "Edge case")
            if len(report.by_edge_case) > 1
            else ""
        )
        + _timings(report)
        + _alignment(report)
        + _handling(report)
        + "<footer>Generated by evalharness · metric definitions in ADR 0016 · aggregates only, "
        "no field values</footer>"
    )
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Evaluation report</title><style>{_CSS}</style></head><body>"
        f"<main class='viz-root'>{body}<div id='tip' role='tooltip'></div></main>"
        f"<script>{_JS}</script></body></html>\n"
    )
