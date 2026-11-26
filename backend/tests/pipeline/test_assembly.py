"""Page assembly rules (ADR 0025)."""

from __future__ import annotations

from ocricr.core.ids import PageId
from ocricr.pipeline.assembly import AssemblyPage, PageRole, assemble, ready

FORM = ("demo", "1.0.0")
OTHER = ("demo", "2.0.0")
REQUIRED = {FORM: frozenset({1, 2}), OTHER: frozenset({1})}


def page(
    index: int,
    status: str = "identified",
    number: int | None = None,
    form: tuple[str, str] | None = FORM,
) -> AssemblyPage:
    identified = status == "identified"
    return AssemblyPage(
        PageId.new(), index, status, form if identified else None, number if identified else None
    )


def shape(pages: list[AssemblyPage]) -> list[tuple[object, list[tuple[int, str]], str | None]]:
    by_id = {p.page_id: p.source_index for p in pages}
    docs = assemble(pages, REQUIRED)
    return [(d.form, sorted((by_id[i], r.value) for i, r, _ in d.pages), d.problem) for d in docs]


def test_one_complete_document_with_attachment_and_blank_back() -> None:
    pages = [page(0, number=1), page(1, "blank"), page(2, number=2), page(3, "unidentified")]
    assert shape(pages) == [(FORM, [(0, "form_page"), (2, "form_page"), (3, "attachment")], None)]


def test_several_documents_in_one_file() -> None:
    pages = [page(0, number=1), page(1, number=2), page(2, number=1), page(3, number=2)]
    assert shape(pages) == [
        (FORM, [(0, "form_page"), (1, "form_page")], None),
        (FORM, [(2, "form_page"), (3, "form_page")], None),
    ]


def test_pages_scanned_out_of_order() -> None:
    pages = [page(0, number=2), page(1, number=1)]
    assert shape(pages) == [(FORM, [(0, "form_page"), (1, "form_page")], None)]


def test_missing_required_page() -> None:
    assert shape([page(0, number=1)]) == [(FORM, [(0, "form_page")], "page_missing")]
    assert shape([page(0, number=2)]) == [(FORM, [(0, "form_page")], "page_missing")]


def test_rejected_page_leaves_a_gap() -> None:
    pages = [page(0, number=1), page(1, "rejected")]
    assert shape(pages) == [(FORM, [(0, "form_page")], "page_missing")]


def test_duplicate_page() -> None:
    pages = [page(0, number=1), page(1, number=2), page(2, number=2)]
    (document,) = shape(pages)
    assert document[2] == "page_duplicate"


def test_mixed_versions_become_separate_documents() -> None:
    pages = [page(0, number=1), page(1, number=2), page(2, number=1, form=OTHER)]
    assert [(f, problem) for f, _, problem in shape(pages)] == [(FORM, None), (OTHER, None)]


def test_attachments_before_any_form_page_join_the_first_document() -> None:
    pages = [page(0, "unidentified"), page(1, number=1), page(2, number=2)]
    assert shape(pages) == [(FORM, [(0, "attachment"), (1, "form_page"), (2, "form_page")], None)]


def test_no_identified_page_means_unknown_form() -> None:
    pages = [page(0, "unidentified"), page(1, "blank"), page(2, "unidentified")]
    assert shape(pages) == [(None, [(0, "attachment"), (2, "attachment")], "form_unknown")]


def test_nothing_usable_creates_no_document() -> None:
    assert shape([page(0, "blank"), page(1, "rejected"), page(2, "failed")]) == []


def test_assembly_waits_for_pages_in_progress_or_with_a_supervisor() -> None:
    assert ready([page(0, number=1), page(1, "blank")])
    for waiting in ("decoded", "checked", "preprocessed", "needs_classification"):
        assert not ready([page(0, number=1), page(1, waiting)])
    assert not ready([])
    assert PageRole.FORM_PAGE.value == "form_page"
