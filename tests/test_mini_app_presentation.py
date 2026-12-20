"""Presentation contract and access boundary; no marketplace or bot writes."""

import os
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import event, text

from presentation.models import CandidateDTO, decimal_text, image_reference, stored_url
from presentation.reader import Reader, research_records
from presentation.server import create_app, cursor_decode, cursor_encode

ASSET = "EQ" + "A" * 46
COLLECTION = "EQ" + "B" * 46
URL = f"https://getgems.io/collection/{COLLECTION}/{ASSET}"


def item(identity="a" * 64):
    at = datetime.now(UTC)
    return CandidateDTO(
        id=identity,
        asset_address=ASSET,
        collection_address=COLLECTION,
        observed_at=at,
        noticed_at=at,
        signal_type="RESEARCH_CANDIDATE",
        policy_version="TEST_ONLY",
        research_only=True,
        evidence_as_of=at,
    )


def test_only_exact_stored_identity_url_is_accepted():
    assert stored_url(URL, ASSET, COLLECTION) == URL
    assert stored_url(URL, "EQ" + "C" * 46, COLLECTION) is None
    assert stored_url(URL, ASSET, "EQ" + "D" * 46) is None
    assert stored_url(None, ASSET, COLLECTION) is None
    assert stored_url("https://getgems.io/", ASSET, COLLECTION) is None
    assert stored_url(f"https://getgems.io/buy/{COLLECTION}/{ASSET}", ASSET, COLLECTION) is None


def test_unknown_is_null_not_zero_and_public_fields_are_explicit():
    dto = item().model_dump(mode="json")
    assert dto["ask_ton"] is None and dto["sold_1h"] is None
    assert dto["provider_sold_price_ton"] is None and dto["status"] == "UNKNOWN"
    assert dto["research_only"] is True and dto["paper_only"] is True
    assert not {"payload", "actor", "buyer", "seller", "profit", "wallet"}.intersection(dto)
    assert decimal_text(None) is None
    assert decimal_text("NaN") is None
    assert decimal_text(Decimal("0")) == "0"


def test_images_do_not_expose_private_urls_or_query_secrets():
    assert image_reference("https://127.0.0.1/image") is None
    assert image_reference("https://getgems.io/image?token=secret") is None
    assert image_reference("http://getgems.io/image") is None
    assert image_reference("https://getgems.io/image") == "https://getgems.io/image"


def test_cursor_retains_stable_asof_and_rejects_unbounded_input():
    dto = item()
    before, at = cursor_decode(cursor_encode(dto, dto.noticed_at))
    assert before == (dto.noticed_at, dto.id) and at == dto.noticed_at
    with pytest.raises(Exception) as exc:
        cursor_decode("x" * 600)
    assert exc.value.status_code == 422


def test_real_research_export_is_explicit_frozen_research_not_native_watch():
    records = research_records()
    assert records
    assert all(d.research_only and d.signal_type == "RESEARCH_CANDIDATE" for d, _, _ in records)
    assert len({d.id for d, _, _ in records}) == len(records)
    assert all(available >= d.evidence_as_of for d, available, _ in records)


@pytest.mark.asyncio
async def test_ui_is_read_only_bounded_and_remote_access_denied(monkeypatch):
    import presentation.server as server

    class FakeReader:
        def __init__(self, *args):
            self.stale_seconds = 900
            self.research = []

        async def candidates(self, at, before=None, limit=51, identity=None):
            return [item(identity or "a" * 64)]

    monkeypatch.setattr(server, "Reader", FakeReader)
    app = create_app(sessions=object())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        result = await client.get("/ui/history")
        assert result.status_code == 200
        assert result.json()["items"][0]["ask_ton"] is None
        assert (await client.get("/ui/candidates")).json()["items"] == []
        assert (await client.post("/ui/history")).status_code == 405
        assert (await client.get("/ui/history?limit=99999")).status_code == 422
        assert (await client.get("/ui/history?cursor=garbage")).status_code == 422
        assert (await client.get("/ui/status", headers={"host": "evil.invalid"})).status_code == 400
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("10.0.0.1", 1)), base_url="http://testserver"
    ) as client:
        assert (await client.get("/ui/history")).status_code == 403


@pytest.mark.integration
@pytest.mark.asyncio
async def test_postgres_projection_uses_read_only_connection_and_only_selects():
    if os.environ.get("RADAR_UI_LIVE_READONLY_TEST") != "1":
        pytest.skip("Explicit local read-only PostgreSQL smoke required")
    from app.config import Settings
    from app.db import status_database

    cfg = Settings()
    engine, sessions = status_database(cfg)
    statements = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def track(conn, cursor, statement, parameters, context, executemany):
        verb = statement.lstrip().split()[0].upper()
        statements.append(verb)
        assert verb in {"SELECT", "SET"}, "Presentation must never mutate PostgreSQL"

    try:
        async with sessions.begin() as session:
            assert (
                await session.scalar(
                    text("SELECT current_setting('default_transaction_read_only')")
                )
                == "on"
            )
        reader = Reader(sessions, cfg.analytics_stale_seconds)
        page = await reader.candidates(datetime.now(UTC), limit=3)
        assert len(page) <= 3
        assert all(d.paper_only for d in page)
        if page:
            result = await reader.candidates(datetime.now(UTC), limit=1, identity=page[0].id)
            assert result[0].id == page[0].id
        assert statements
    finally:
        await engine.dispose()
