"""The machine's reading as a proposal in the verification screen, and how good it was (demo plan
items 4 and 5).

A proposal only fills the input: nothing is final until a person submits it. Of two
blind keys only slot 1 shows it (whoever holds that slot, in either order), so the other key and an
adjudication stay independent of the machine.
A reading that the field's keying rules would refuse is not offered.

The report counts; it never opens a value. A reading counts as right only when it equals the
field's final value after normalization; a field that ends as illegible or empty makes any reading
wrong.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import Engine, func, select

from ocricr.core.db import tenant_transaction
from ocricr.core.ids import TenantId
from ocricr.core.schemas.formdef import Criticality, FieldDef
from ocricr.core.tenancy import tenant_scope
from ocricr.pipeline.api import same_value
from ocricr.review.definitions import Definitions
from ocricr.review.tables import review_actions, review_documents, review_fields, review_tasks
from ocricr.validation.api import KeyingError, normalize, prepare

PROPOSAL_SLOT: Final = 1
"""The blind key whose holder sees the reading."""


def usable(field: FieldDef, value: str | bool | None) -> str | bool | None:
    """The reading as a person could have keyed it, or None if there is nothing to offer."""
    if value is None:
        return None
    try:
        return prepare(field, value).written
    except KeyingError:
        return None


def matches(field: FieldDef, reading: str | bool, normalized: str | bool | None) -> bool:
    """Whether a usable reading equals a normalized value; never equal to a mark (None)."""
    return normalized is not None and normalize(field, prepare(field, reading).base) == normalized


def agrees(field: FieldDef, card_values: Iterable[str], normalized: str) -> bool:
    """Whether a typed value is one of the ways a card states it, apart from case, spaces and
    punctuation. A card value that the field can't hold at all is compared as it stands."""
    for text in card_values:
        try:
            said = normalize(field, prepare(field, text).base)
        except KeyingError:
            said = text
        if isinstance(said, str) and same_value(said, normalized):
            return True
    return False


# ---------------------------------------------------------------- report


@dataclass(frozen=True, slots=True)
class Accuracy:
    group: str
    """A field type, or ``form@version field`` for a critical field."""
    fields: int
    """Final values."""
    read: int
    """Of those, the fields with a usable reading."""
    right: int


@dataclass(frozen=True, slots=True)
class CriticalAccuracy:
    form_id: str
    label: str
    label_bn: str | None
    fields: int
    read: int
    right: int


@dataclass(frozen=True, slots=True)
class ReadingAccuracy:
    documents: int
    by_type: tuple[Accuracy, ...]
    critical: tuple[CriticalAccuracy, ...]
    """In form order; the versions of a form together."""


def reading_accuracy(
    engine: Engine, tenant: TenantId, definitions: Definitions, since: datetime
) -> ReadingAccuracy:
    """How the readings of the forms finished since then compare with their final values. Counts
    only, for the Overview page."""
    d, f = review_documents, review_fields
    finished = (d.c.status == "done", d.c.updated_at >= since)
    counted = (
        select(d.c.form_id, d.c.form_version, f.c.field_name, f.c.proposal, func.count())
        .join_from(d, f, d.c.document_id == f.c.document_id)
        .where(*finished, f.c.state == "final")
        .group_by(d.c.form_id, d.c.form_version, f.c.field_name, f.c.proposal)
    )
    with tenant_scope(tenant), tenant_transaction(engine) as conn:
        documents = conn.execute(select(func.count()).select_from(d).where(*finished)).scalar_one()
        counts = conn.execute(counted).all()
    types: defaultdict[str, Counter[str | None]] = defaultdict(Counter)
    critical: defaultdict[tuple[str, str], Counter[str | None]] = defaultdict(Counter)
    latest: dict[tuple[str, str], tuple[int, FieldDef]] = {}
    for form_id, version, name, outcome, n in sorted(counts, key=lambda r: (r[0], r[1])):
        definition = definitions.definition(tenant, form_id, version)
        if definition is None:  # published versions are never removed
            continue
        field = definition.field(name)
        types[field.spec.type][outcome] += n
        if field.criticality is Criticality.CRITICAL:
            critical[(form_id, name)][outcome] += n
            latest[(form_id, name)] = (definition.fields.index(field), field)
    return ReadingAccuracy(
        documents,
        _accuracy(types.items()),
        tuple(
            CriticalAccuracy(
                key[0],
                latest[key][1].label.en,
                latest[key][1].label.bn,
                critical[key].total(),
                critical[key]["right"] + critical[key]["wrong"],
                critical[key]["right"],
            )
            for key in sorted(critical, key=lambda k: (k[0], latest[k][0]))
        ),
    )


@dataclass(frozen=True, slots=True)
class Handling:
    field_type: str
    shown: bool
    """Whether the person started from the machine's reading."""
    keys: int
    median_ms: float
    p90_ms: float


@dataclass(frozen=True, slots=True)
class ProposalReport:
    by_type: tuple[Accuracy, ...]
    critical: tuple[Accuracy, ...]
    handling: tuple[Handling, ...]


def proposal_report(
    engine: Engine, tenant: TenantId, definitions: Definitions, form: str | None = None
) -> ProposalReport:
    """Aggregates over a tenant's review work; ``form`` limits it to one ``id@version``."""
    d, f, a, t = review_documents, review_fields, review_actions, review_tasks
    only = [] if form is None else [d.c.form_id + "@" + d.c.form_version == form]
    counted = (
        select(d.c.form_id, d.c.form_version, f.c.field_name, f.c.proposal, func.count())
        .join_from(f, d, d.c.document_id == f.c.document_id)
        .where(f.c.state == "final", *only)
        .group_by(d.c.form_id, d.c.form_version, f.c.field_name, f.c.proposal)
    )
    shown = a.c.proposal.is_not(None)
    timed = (
        select(
            t.c.field_type,
            shown,
            func.count(),
            func.percentile_cont(0.5).within_group(a.c.duration_ms),
            func.percentile_cont(0.9).within_group(a.c.duration_ms),
        )
        .join_from(a, t, t.c.id == a.c.task_id)
        .join(d, d.c.document_id == a.c.document_id)
        # First submissions only: a correction (undo) times the second look, not the work.
        .where(a.c.action.in_(("key", "mark")), a.c.duration_ms.is_not(None), *only)
        .group_by(t.c.field_type, shown)
        .order_by(t.c.field_type, shown)
    )
    with tenant_scope(tenant), tenant_transaction(engine) as conn:
        counts = conn.execute(counted).all()
        times = conn.execute(timed).all()

    types: defaultdict[str, Counter[str | None]] = defaultdict(Counter)
    critical: defaultdict[str, Counter[str | None]] = defaultdict(Counter)
    for form_id, version, name, outcome, n in counts:
        definition = definitions.definition(tenant, form_id, version)
        if definition is None:  # published versions are never removed
            types["unknown"][outcome] += n
            continue
        field = definition.field(name)
        types[field.spec.type][outcome] += n
        if field.criticality is Criticality.CRITICAL:
            critical[f"{form_id}@{version} {name}"][outcome] += n
    return ProposalReport(
        _accuracy(types.items()),
        _accuracy(critical.items()),
        tuple(Handling(*row) for row in times),
    )


def _accuracy(groups: Iterable[tuple[str, Counter[str | None]]]) -> tuple[Accuracy, ...]:
    return tuple(
        Accuracy(name, c.total(), c["right"] + c["wrong"], c["right"]) for name, c in sorted(groups)
    )


def wilson(k: int, n: int) -> tuple[float, float]:
    """The 95% Wilson interval for a proportion k/n."""
    z = 1.96
    p, spread = k / n, z * z / n
    centre = (p + spread / 2) / (1 + spread)
    half = z / (1 + spread) * math.sqrt(p * (1 - p) / n + spread / (4 * n))
    return max(0.0, centre - half), min(1.0, centre + half)


def render_proposals(report: ProposalReport) -> str:
    """The report as Markdown."""
    lines = ["# Machine readings checked by people", ""]
    for title, rows in (("Field type", report.by_type), ("Critical field", report.critical)):
        lines += [
            f"| {title} | Final values | Read by machine | Right | Share right (95% interval) |",
            "|---|---:|---:|---:|---|",
        ]
        for r in rows:
            share = "-"
            if r.read:
                low, high = wilson(r.right, r.read)
                share = f"{r.right / r.read:.1%} ({low:.1%} to {high:.1%})"
            lines.append(f"| {r.group} | {r.fields} | {r.read} | {r.right} | {share} |")
        lines.append("")
    lines += [
        "| Field type | Started from | Keys | Median time | 90th percentile |",
        "|---|---|---:|---:|---:|",
    ]
    for h in report.handling:
        start = "the machine's reading" if h.shown else "an empty input"
        lines.append(
            f"| {h.field_type} | {start} | {h.keys} "
            f"| {h.median_ms / 1000:.1f} s | {h.p90_ms / 1000:.1f} s |"
        )
    lines += [
        "",
        "Right: equal to the final value after normalization. Fields without a reading start "
        "empty, and so does the other of two blind keys, so the two "
        "times are not from identical work.",
        "",
    ]
    return "\n".join(lines)
