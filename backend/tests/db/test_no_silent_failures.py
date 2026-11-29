"""No silent failures (Phase 1 plan §8; CLAUDE.md workflow; step 19d-1).

A batch with every edge case ``synthgen`` can produce, plus the refusals intake and QA exist
for, goes through the worker's real handlers (``worker.wiring``, as in the PII canary test). When
the queue is empty, every file, page and document must have ended somewhere a person can see it:
a result on its way (in review), or an exception queue of the supervision API with a reason
code. Nothing may be left in a processing state unless a supervisor is shown why, and no job may
be left dead.

Found by this test: a page QA refused (a bitonal scan) outside any document had its reason only
in the database; its file showed as decoded. Such pages now have their own supervisor queue
(``pages``) and overview count.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import Engine, text

from ocricr.core.permissions import Role
from synthgen.config import EdgeCaseRates, load_config
from synthgen.generate import generate_dataset
from synthgen.template import load_bundle

from ..conftest import PgDatabase
from ..ingestion.fake_clamd import MARKER
from .test_page_stages import FORMS
from .test_pii_canary import Loop

DEMO = FORMS / "demo-aof"
DOCUMENT_CASES = ("blank_back", "attachment", "page_order_swapped", "missing_page", "stamp")
FIELD_CASES = (
    "strike_through",
    "overwrite",
    "outside_box",
    "scribbled_checkbox",
    "bangla_text",
    "missing_required",
)
IN_FLIGHT_PAGES = {"decoded", "checked", "preprocessed", "identified"}
IN_FLIGHT_DOCUMENTS = {"received", "preprocessed", "classified", "extracted"}
QUEUES = ("review", "documents", "classification", "uploads", "pages")


def hexid(value: object) -> str:
    """The same ID from the database (UUID) and from the API (``upl_…``, ``doc_…``)."""
    return str(value).rpartition("_")[2].replace("-", "")


@pytest.fixture
def loop(
    app_engine: Engine, owner_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Loop]:
    """The installation as production wires it (shared with the PII canary test)."""
    installation = Loop(app_engine, owner_engine, tmp_path, monkeypatch)
    yield installation
    installation.close()


def tiff(pages: list[Image.Image]) -> bytes:
    out = io.BytesIO()
    pages[0].save(
        out, format="TIFF", save_all=True, append_images=pages[1:], compression="tiff_lzw",
        dpi=(300, 300),
    )  # fmt: skip
    return out.getvalue()


def synthetic(root: Path, case: str, rate_of: tuple[str, ...]) -> bytes:
    """One synthetic AOF with the given edge cases switched on, as one multi-page TIFF."""
    rates = EdgeCaseRates.none().model_copy(update=dict.fromkeys(rate_of, 1.0))
    config = load_config(DEMO / "synth.yaml").model_copy(update={"edge_cases": rates})
    out = root / case
    generate_dataset(
        load_bundle(DEMO), config, count=1, seed=3, writer_count=4, out=out, command="t"
    )
    (item,) = sorted((out / "items").iterdir())
    return tiff([Image.open(p).convert("L") for p in sorted(item.glob("page-*"))])


def refusals() -> dict[str, bytes]:
    with Image.open(DEMO / "template" / "page-1.png") as image:
        form = image.convert("L")
    noise = np.random.default_rng(5).integers(0, 255, (form.height, form.width), dtype=np.uint8)
    return {
        "corrupt": b"II*\x00" + b"\x00" * 64,  # a TIFF header and nothing behind it
        "bitonal": tiff([form.convert("1")]),
        "unidentifiable": tiff([Image.fromarray(noise, "L")]),
        "malware": tiff([form]) + MARKER,  # a readable scan carrying the synthetic test pattern
    }


def test_every_page_ends_in_a_result_or_a_reasoned_exception(
    loop: Loop, migrated: PgDatabase, tmp_path: Path
) -> None:
    files = {case: synthetic(tmp_path, case, (case,)) for case in DOCUMENT_CASES}
    files["field_cases"] = synthetic(tmp_path, "field_cases", FIELD_CASES)
    files |= refusals()

    batch = loop.call("op1", Role.OPERATOR, "POST", "/api/v1/batches", json={}).json()
    for data in files.values():
        sent = loop.call(
            "op1", Role.OPERATOR, "POST", f"/api/v1/batches/{batch['id']}/files", content=data,
            headers={"Content-Type": "application/octet-stream"},
        )  # fmt: skip
        assert sent.status_code == 201, sent.text
    loop.call("op1", Role.OPERATOR, "POST", f"/api/v1/batches/{batch['id']}/submit")
    loop.run_worker()

    def rows(sql: str) -> list[tuple[object, ...]]:
        with migrated.admin.begin() as conn:
            return [tuple(r) for r in conn.execute(text(sql), {"t": loop.tenant.uuid})]

    # The queue is drained, and nothing died unnoticed.
    assert rows("SELECT state, count(*) FROM core_jobs WHERE tenant_id = :t AND state "
                "IN ('queued', 'running') GROUP BY 1") == []  # fmt: skip
    dead = rows("SELECT kind FROM core_jobs WHERE tenant_id = :t AND state = 'dead'")

    def queue(name: str) -> dict[str, str | None]:
        found: dict[str, str | None] = {}
        cursor = None
        while True:
            params = {"queue": name, "limit": 100} | ({"cursor": cursor} if cursor else {})
            page = loop.call(
                "checker", Role.SUPERVISOR, "GET", "/api/v1/supervision/exceptions", params=params
            ).json()
            found |= {hexid(item["id"]): item["reason"] for item in page["items"]}
            cursor = page["next_cursor"]
            if cursor is None:
                return found

    queues = {name: queue(name) for name in QUEUES}
    for name, items in queues.items():
        assert all(items.values()), f"exceptions without a reason in {name}: {items}"
    documents = rows("SELECT id, state, reason FROM pipeline_documents WHERE tenant_id = :t")
    pages = rows("SELECT id, status, reason, document_id FROM pipeline_pages WHERE tenant_id = :t")
    uploads = rows("SELECT id, status, reason FROM ingestion_uploads WHERE tenant_id = :t")
    assert documents, "the batch produced documents"
    assert pages, "the batch produced pages"
    listed_documents = set(queues["documents"]) | set(queues["review"])

    # Files: decoded, or refused with a reason and listed for supervisors.
    assert len(uploads) == len(files)
    assert all(u[1] in ("decoded", "rejected") for u in uploads), uploads
    assert all(u[2] for u in uploads if u[1] == "rejected"), uploads
    refused = {hexid(u[0]) for u in uploads if u[1] == "rejected"}
    assert refused <= set(queues["uploads"]), "a refused file is not listed for supervisors"

    # Pages: none left half-way unless its document is listed with a reason (it waits for a
    # person: a missing page, classification); every refused page is listed with its reason.
    for page_id, status, reason, document_id in pages:
        if status in IN_FLIGHT_PAGES:
            assert document_id is not None, f"page {page_id} stopped in {status} on its own"
            assert hexid(document_id) in listed_documents, (
                f"page {page_id} stopped in {status} and nobody is shown its document"
            )
        if status in ("rejected", "failed") and document_id is None:
            assert reason, f"page {page_id} {status} without a reason"
            assert hexid(page_id) in queues["pages"], f"refused page {page_id} is not listed"
        if status == "needs_classification":
            assert hexid(page_id) in queues["classification"], f"page {page_id} is not listed"

    # Documents: in review (a result on its way, or stopped with a reason and listed), or
    # rejected or failed with a reason.
    for document_id, state, reason in documents:
        assert state not in IN_FLIGHT_DOCUMENTS or hexid(document_id) in listed_documents, (
            f"document {document_id} stopped in {state} without being listed"
        )
        if reason is not None and state == "in_review":
            assert hexid(document_id) in listed_documents, f"document {document_id} not listed"
        if state in ("rejected", "failed"):
            assert reason, f"document {document_id} {state} without a reason"
    assert dead == [], f"dead jobs: {dead}"

    # The batch covered what it should.
    expected = {
        "page_missing": "documents",  # the missing_page case
        "form_unknown": "documents",  # the unidentifiable page
        "decode_failed": "uploads",  # the corrupt file
        "malware_found": "uploads",  # refused by the scanner before anything decoded it
        "bitonal_scan": "pages",  # the black-and-white scan, refused by QA
    }
    for reason, name in expected.items():
        assert reason in queues[name].values(), f"no {reason} in {name}: {queues[name]}"
    assert sum(d[1] == "in_review" and d[2] is None for d in documents) >= 5, documents


@pytest.fixture(autouse=True)
def _quiet_numpy() -> None:
    np.seterr(all="ignore")
