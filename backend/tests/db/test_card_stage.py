"""A card scanned behind a form, through the real pipeline (docs/plans/nid-cards.md, step 5)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image, ImageSequence
from sqlalchemy import Engine, text

from ocricr.core.clock import FakeClock
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, TenantId
from ocricr.core.tenancy import tenant_scope
from ocricr.pipeline.api import (
    CardStage,
    CardState,
    CardValues,
    DocumentLifecycle,
    PageRegistry,
    load_card_definitions,
)
from ocricr.pipeline.card_values import forget_cards, store_cards
from synthgen.cards import generate_card, load_card
from synthgen.scan import PROFILES

from ..conftest import PgDatabase
from ..ingestion import samples
from .test_page_stages import CARDS, CATALOG, Env, batch_file, documents_of


@pytest.fixture
def env(migrated: PgDatabase, app_engine: Engine, tmp_path: Path) -> Env:
    return Env(migrated, app_engine, FakeClock(), tmp_path / "objects")


@pytest.fixture
def tenant() -> TenantId:
    return TenantId.new()


def test_a_card_behind_the_form_is_read_and_sealed(env: Env, tenant: TenantId) -> None:
    card = generate_card(load_card(CARDS / "nid-smart"), 1, 5, PROFILES["typical"], "scan")
    with Image.open(io.BytesIO(batch_file(["p1", "p2"]))) as tiff:
        frames = [f.convert("L") for f in ImageSequence.Iterator(tiff)]
    side = card.pages[0]
    scale = 300 / side.dpi
    size = (round(side.image.width * scale), round(side.image.height * scale))
    frames.append(side.image.convert("L").resize(size))
    data = samples.encode(
        frames[0],
        "TIFF",
        save_all=True,
        append_images=frames[1:],
        compression="tiff_lzw",
        dpi=(300, 300),
    )
    upload_id = env.upload(tenant, data)
    env.run_all()
    (document_id,) = documents_of(env, tenant, upload_id)
    assert isinstance(document_id, DocumentId)
    with tenant_scope(tenant), tenant_transaction(env.engine) as conn:
        assert DocumentLifecycle(env.queue, env.clock).get(conn, document_id).state.value == (
            "extracted"
        )
        values = CardValues(env.cipher)
        read = values.get(conn, tenant, document_id, "nid_number")
        # The form is blank and there is no text model: nothing says whose card this is.
        assert read is not None
        assert (read.state, read.values) == (CardState.UNMATCHED, ())
        assert values.get(conn, tenant, document_id, "email") is None
        # Told whose it is, the stage seals what the card says.
        stage = CardStage(env.store, env.clock, env.cipher, load_card_definitions(CARDS))
        form = CATALOG.forms(tenant)[0].definition
        number = str(card.values["nid_number"].normalized)
        pages = PageRegistry(env.clock).for_document(conn, document_id)
        rows = stage.read(tenant, document_id, form, pages, {"nid_number": number})
        forget_cards(conn, document_id)
        store_cards(conn, rows)
        read = values.get(conn, tenant, document_id, "nid_number")
        assert read is not None
        assert read.values[0] == number
        sealed = conn.execute(text("SELECT reading FROM pipeline_card_values")).scalars()
        assert all(number.encode() not in bytes(r) for r in sealed if r is not None)
