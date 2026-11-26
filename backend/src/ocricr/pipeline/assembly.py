"""Grouping an upload's pages into documents (Phase 1 plan §5.6; ADR 0025).

A pure function, so every rule is easy to test:

- A page identified as page 1 of a form starts a document.
- A later page of the same form and version joins the nearest preceding document that lacks it, or,
  if scanned out of order, the nearest following one.
- A page with nothing to join forms a document of its own, which lacks page 1 (``page_missing``).
- A page that repeats a page its document already has marks that document ``page_duplicate``.
- Unidentified pages become attachments of the nearest preceding document (e.g. NID photocopies
  stapled behind the form), or the next one if they come first.
- An upload with no identified page at all becomes one document of unknown form
  (``form_unknown``), so a supervisor can classify it.
- A document without every required page of its form is marked ``page_missing``.
- Blank, rejected and failed pages join no document; they keep their own status and reason.

Assembly only runs once no page is still being processed or waiting for a supervisor.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from ocricr.core.ids import PageId


class PageRole(StrEnum):
    FORM_PAGE = "form_page"
    ATTACHMENT = "attachment"


@dataclass(frozen=True, slots=True)
class AssemblyPage:
    page_id: PageId
    source_index: int
    status: str
    form: tuple[str, str] | None = None
    """(form ID, version) when identified."""
    form_page: int | None = None


@dataclass(slots=True)
class PlannedDocument:
    form: tuple[str, str] | None
    start: int
    pages: list[tuple[PageId, PageRole, int | None]] = field(default_factory=list)
    problem: str | None = None

    def has_page(self, number: int) -> bool:
        return any(n == number for _, role, n in self.pages if role is PageRole.FORM_PAGE)


WAITING = frozenset({"decoded", "checked", "preprocessed", "needs_classification"})
"""Page statuses that mean assembly must wait."""


def ready(pages: Sequence[AssemblyPage]) -> bool:
    return bool(pages) and all(p.status not in WAITING for p in pages)


def assemble(
    pages: Sequence[AssemblyPage], required_pages: Mapping[tuple[str, str], frozenset[int]]
) -> list[PlannedDocument]:
    """Documents for one upload. ``required_pages`` maps each form version to its required pages."""
    ordered = sorted(pages, key=lambda p: p.source_index)
    identified = [p for p in ordered if p.status == "identified" and p.form and p.form_page]
    documents = [
        PlannedDocument(p.form, p.source_index, [(p.page_id, PageRole.FORM_PAGE, 1)])
        for p in identified
        if p.form_page == 1
    ]
    for page in identified:
        if page.form_page == 1:
            continue
        number = page.form_page
        if page.form is None or number is None:  # excluded by the filter above
            continue
        same_form = [d for d in documents if d.form == page.form]
        before = [d for d in same_form if d.start < page.source_index and not d.has_page(number)]
        after = [d for d in same_form if d.start > page.source_index and not d.has_page(number)]
        if before:
            target = before[-1]
        elif after:
            target = after[0]
        else:
            earlier = [d for d in same_form if d.start < page.source_index]
            if earlier:  # its document already has this page number
                target = earlier[-1]
                target.problem = target.problem or "page_duplicate"
            else:
                target = PlannedDocument(page.form, page.source_index)
                documents.append(target)
        target.pages.append((page.page_id, PageRole.FORM_PAGE, number))

    documents.sort(key=lambda d: d.start)
    unidentified = [p for p in ordered if p.status == "unidentified"]
    if unidentified and not documents:
        unknown = PlannedDocument(None, unidentified[0].source_index, problem="form_unknown")
        unknown.pages = [(p.page_id, PageRole.ATTACHMENT, None) for p in unidentified]
        return [unknown]
    for page in unidentified:
        before = [d for d in documents if d.start < page.source_index]
        target = before[-1] if before else documents[0]
        target.pages.append((page.page_id, PageRole.ATTACHMENT, None))

    for document in documents:
        if document.form is None or document.problem is not None:
            continue
        needed = required_pages.get(document.form, frozenset())
        if any(not document.has_page(n) for n in needed):
            document.problem = "page_missing"
    return documents
