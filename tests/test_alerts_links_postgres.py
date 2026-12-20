"""Real PostgreSQL: exact current source URLs require canonical, clocked proof."""

# ruff: noqa: F811
from datetime import timedelta
from uuid import uuid4

import pytest

from app.alerts.links import GETGEMS_ROUTE_VERSION, current
from app.domain import utcnow
from app.identity.models import IdentityEvidence
from app.models import (
    CollectionAlias,
    CollectionRow,
    CollectorRun,
    Gift,
    GiftAlias,
    Listing,
    ListingSnapshot,
    Marketplace,
)
from tests.test_analytics_repository import analytics_storage  # noqa: F401

pytestmark = pytest.mark.integration
ADDRESS = "EQ" + "A" * 46
COLLECTION = "EQ" + "B" * 46


@pytest.fixture
async def link_data(analytics_storage):
    engine, sessions, _ = analytics_storage
    at = utcnow() - timedelta(seconds=30)
    gift_id = uuid4()
    async with sessions.begin() as s:
        s.add_all([Marketplace(id=x, name=x) for x in ("getgems", "portals", "tonnel", "telegram")])
        s.add(CollectionRow(id="42", name="Same display name"))
        await s.flush()
        s.add(
            Gift(
                id=gift_id,
                collection_id="42",
                number=42,
                canonical_key="synthetic-link",
                collection_verified=True,
                telegram_slug="FreshSocks-42",
            )
        )
        s.add(
            CollectionAlias(
                source="getgems",
                source_collection_id=COLLECTION,
                collection_id="42",
                mapping_evidence="synthetic-proof",
                created_at=at,
            )
        )

    async def add(
        source,
        *,
        url=None,
        canonical=None,
        proof_status="CANONICAL_CONFIRMED",
        observed=None,
        ingested=None,
        status="listed",
        provenance=None,
        proof_gift=None,
    ):
        target = canonical or gift_id
        observed = observed or at
        ingested = ingested or observed
        native = (
            ADDRESS
            if source == "getgems"
            else "1042"
            if source == "tonnel"
            else "exact-uuid"
            if source == "portals"
            else "native42"
        )
        lid = uuid4()
        qid = uuid4()
        run = uuid4()
        async with sessions.begin() as s:
            s.add(CollectorRun(id=run, source=source, started_at=observed, status="partial"))
            s.add(GiftAlias(source=source, source_gift_id=native, gift_id=target))
            s.add(
                Listing(
                    id=lid,
                    source=source,
                    source_listing_id=native,
                    gift_id=target,
                    collection_id="42",
                    currency="TON",
                    last_observed_at=observed,
                    active=True,
                )
            )
            await s.flush()
            s.add(
                ListingSnapshot(
                    id=qid,
                    listing_id=lid,
                    run_id=run,
                    status=status,
                    currency="TON",
                    price=10,
                    observed_at=observed,
                    ingested_at=ingested,
                    listing_url=url,
                    provenance=provenance or {},
                )
            )
            s.add(
                IdentityEvidence(
                    canonical_gift_id=proof_gift or target,
                    source=source,
                    source_listing_id=native,
                    source_gift_id=native,
                    currency="TON",
                    source_url=url,
                    origin_id=str(qid),
                    identity_version="synthetic",
                    status=proof_status,
                    observed_at=observed,
                    ingested_at=ingested,
                    identity_evidence={"source_snapshot_id": str(qid)},
                )
            )
        return lid, qid

    return sessions, gift_id, at, add


async def test_exact_stored_url_not_homepage_and_no_wrong_canonical_gift(link_data):
    sessions, gift, at, add = link_data
    url = "https://portal-market.com/gift/exact-uuid"
    await add("portals", url=url)
    async with sessions() as s:
        result = await current(s, gift, utcnow())
        assert [i["url"] for i in result["items"]] == [url]
        assert result["items"][0]["basis"] == "persisted_listing_url"
        assert not (await current(s, uuid4(), utcnow()))["items"]


async def test_confirmed_id_and_collection_enable_only_verified_getgems_route(link_data):
    sessions, gift, at, add = link_data
    await add(
        "getgems",
        provenance={"source_collection_id": COLLECTION, "mapping_evidence": "synthetic-proof"},
    )
    async with sessions() as s:
        row = (await current(s, gift, utcnow()))["items"][0]
        assert row["url"] == f"https://getgems.io/collection/{COLLECTION}/{ADDRESS}"
        assert row["basis"] == GETGEMS_ROUTE_VERSION


@pytest.mark.parametrize("source", ["portals", "tonnel", "getgems"])
async def test_missing_url_and_unverified_route_inputs_never_guessed(link_data, source):
    sessions, gift, at, add = link_data
    await add(source)
    async with sessions() as s:
        result = await current(s, gift, utcnow())
        assert not result["items"]
        assert result["excluded"][0]["reason"] == "EXACT_URL_UNAVAILABLE"


@pytest.mark.parametrize("state", ["CANONICAL_CONFLICT", "UNRESOLVED", "CANONICAL_PROBABLE"])
async def test_identity_conflict_or_unresolved_never_authorize_url(link_data, state):
    sessions, gift, at, add = link_data
    await add("portals", url="https://portal-market.com/gift/exact-uuid", proof_status=state)
    async with sessions() as s:
        assert not (await current(s, gift, utcnow()))["items"]


async def test_conflicting_secondary_source_suppresses_unsafe_cross_market_links(link_data):
    sessions, gift, at, add = link_data
    await add("getgems", url="https://getgems.io/nft/" + ADDRESS)
    await add(
        "portals",
        url="https://portal-market.com/gift/exact-uuid",
        proof_status="CANONICAL_CONFLICT",
    )
    async with sessions() as s:
        result = await current(s, gift, utcnow())
        assert result["reason"] == "IDENTITY_CONFLICT" and not result["items"]


async def test_new_wrong_canonical_proof_cannot_hide_behind_previous_target(link_data):
    sessions, gift, at, add = link_data
    await add("portals", url="https://portal-market.com/gift/exact-uuid")
    other = uuid4()
    async with sessions.begin() as s:
        s.add(
            Gift(
                id=other,
                collection_id="42",
                number=43,
                canonical_key="synthetic-other",
                collection_verified=True,
            )
        )
        await s.flush()
        s.add(
            IdentityEvidence(
                canonical_gift_id=other,
                source="portals",
                source_gift_id="exact-uuid",
                source_listing_id="exact-uuid",
                currency="TON",
                origin_id="reassigned",
                identity_version="synthetic",
                status="CANONICAL_CONFIRMED",
                observed_at=at + timedelta(seconds=1),
                ingested_at=at + timedelta(seconds=1),
                identity_evidence={},
            )
        )
    async with sessions() as s:
        assert not (await current(s, gift, utcnow()))["items"]


async def test_stale_missing_and_future_ingestion_are_not_current_prices(link_data):
    sessions, gift, at, add = link_data
    await add(
        "portals", url="https://portal-market.com/gift/exact-uuid", observed=at - timedelta(hours=1)
    )
    await add(
        "tonnel",
        url="https://marketplace.tonnel.network/gift/1042",
        ingested=utcnow() + timedelta(hours=1),
    )
    await add("getgems", url="https://getgems.io/nft/" + ADDRESS, status="missing_unconfirmed")
    async with sessions() as s:
        assert not (await current(s, gift, utcnow()))["items"]


async def test_telegram_requires_exact_canonical_slug_not_display_name(link_data):
    sessions, gift, at, add = link_data
    await add("telegram", url="https://t.me/nft/OtherGift-42")
    async with sessions() as s:
        assert not (await current(s, gift, utcnow()))["items"]


async def test_historical_exact_gift_page_does_not_claim_fresh_native_ask(link_data):
    sessions, gift, at, add = link_data
    url = "https://t.me/nft/FreshSocks-42"
    await add("telegram", url=url, observed=at - timedelta(hours=1))
    async with sessions() as s:
        result = await current(s, gift, utcnow())
        assert not result["items"] and result["canonical_url"] == url


async def test_exact_telegram_gift_listing_has_native_ask(link_data):
    sessions, gift, at, add = link_data
    url = "https://t.me/nft/FreshSocks-42"
    await add("telegram", url=url)
    async with sessions() as s:
        result = await current(s, gift, utcnow())
        assert result["items"][0]["url"] == url and result["items"][0]["ask"] == "10.000000000"
