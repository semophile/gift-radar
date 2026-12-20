"""Real PostgreSQL: cached canonical imagery, immutable decisions and causal GETs."""

# ruff: noqa: F811
import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.domain import utcnow
from app.flip.api import router
from app.flip.models import FlipPolicy
from app.flip.repository import append_artifact
from app.flip.storage import FlipArtifact
from app.flip.visual import extract_features, resolve_image, visual_facts
from app.flip.worker import current_candidate_ids
from app.identity.models import IdentityEvidence
from app.models import CollectionRow, Gift, ListingSnapshot
from tests.test_analytics import AT, target
from tests.test_analytics_repository import analytics_storage, seeded  # noqa: F401
from tests.test_flip import png
from tests.test_getgems_postgres import evidence_storage  # noqa: F401

pytestmark = pytest.mark.integration
ADDRESS = "EQ" + "A" * 46
URL = "https://i.getgems.io/synthetic.png"


async def test_candidates_only_fresh_latest_known_quotes_rotate_without_mutating_history(seeded):
    _, sessions, _, fixture = seeded
    latest = {}
    for q in fixture.quotes:
        if max(q.observed_at, q.ingested_at) <= AT:
            old = latest.get(q.listing_id)
            if old is None or (q.observed_at, q.ingested_at) > (old.observed_at, old.ingested_at):
                latest[q.listing_id] = q
    expected = sorted(
        UUID(q.listing_id)
        for q in latest.values()
        if q.status == "listed"
        and q.price is not None
        and q.price > 0
        and (AT - q.observed_at).total_seconds() <= 900
    )
    policy = FlipPolicy(max_candidates=2)
    async with sessions.begin() as s:
        before = await s.scalar(select(func.count()).select_from(ListingSnapshot))
        first = await current_candidate_ids(s, AT, policy)
        assert first == expected[:2]
        assert await current_candidate_ids(s, AT, policy, str(first[-1])) == expected[2:4]
        assert await current_candidate_ids(s, AT, policy, str(expected[-1])) == first
        assert await current_candidate_ids(s, AT + timedelta(days=2), policy) == []
        assert await s.scalar(select(func.count()).select_from(ListingSnapshot)) == before
    q = target(fixture)
    async with sessions.begin() as s:
        s.add(
            ListingSnapshot(
                listing_id=UUID(q.listing_id),
                run_id=UUID(q.run_id),
                status="missing_unconfirmed",
                currency=q.currency,
                price=None,
                observed_at=AT - timedelta(seconds=1),
                ingested_at=AT - timedelta(seconds=1),
            )
        )
    async with sessions.begin() as s:
        assert UUID(q.listing_id) not in await current_candidate_ids(s, AT, FlipPolicy())


async def seed(sessions):
    at = utcnow() - timedelta(minutes=10)
    gift = uuid4()
    async with sessions.begin() as s:
        s.add(CollectionRow(id="42", name="Synthetic"))
        await s.flush()
        s.add(
            Gift(
                id=gift,
                canonical_key="synthetic-visual",
                collection_id="42",
                number=42,
                collection_verified=True,
            )
        )
        await s.flush()
        s.add(
            IdentityEvidence(
                canonical_gift_id=gift,
                source="getgems",
                source_gift_id=ADDRESS,
                status="CANONICAL_CONFIRMED",
                origin_id="synthetic",
                identity_version="test",
                identity_evidence={},
                observed_at=at,
                ingested_at=at,
            )
        )
    return gift, at


async def test_asset_and_descriptor_reuse_not_per_quote(evidence_storage, tmp_path):
    engine, sessions, _ = evidence_storage
    gift, at = await seed(sessions)
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, headers={"content-type": "image/png"}, content=png())

    transport = httpx.MockTransport(respond)
    async with sessions.begin() as s:
        asset, new = await resolve_image(
            s,
            gift,
            ADDRESS,
            {"address": ADDRESS, "image": URL},
            at,
            cache_dir=tmp_path,
            transport=transport,
        )
        descriptor, created = await extract_features(s, asset, cache_dir=tmp_path)
        assert new and created
        frozen = descriptor.payload.copy()
    # 20 repeated quotes / resolutions reuse the exact same asset and descriptor.
    for _ in range(20):
        async with sessions.begin() as s:
            asset, new = await resolve_image(
                s,
                gift,
                ADDRESS,
                {"address": ADDRESS, "image": URL},
                at,
                cache_dir=tmp_path,
                transport=transport,
            )
            descriptor, created = await extract_features(s, asset, cache_dir=tmp_path)
            assert not new and not created and descriptor.payload == frozen
    assert len(calls) == 1 and len(list(tmp_path.iterdir())) == 1
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(FlipArtifact)) == 2
        assert await visual_facts(s, [gift], at) == ()
        assert len(await visual_facts(s, [gift], utcnow())) == 1
    with pytest.raises(DBAPIError):
        async with engine.begin() as c:
            await c.execute(text("UPDATE flip_artifacts SET payload='{}'"))


async def test_changed_image_version_keeps_old_asof(evidence_storage, tmp_path):
    _, sessions, _ = evidence_storage
    gift, at = await seed(sessions)
    async with sessions.begin() as s:
        first, _ = await resolve_image(
            s,
            gift,
            ADDRESS,
            {"address": ADDRESS, "image": URL},
            at,
            cache_dir=tmp_path,
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, headers={"content-type": "image/png"}, content=png())
            ),
        )
        old, _ = await extract_features(s, first, cache_dir=tmp_path)
    cutoff = utcnow()
    async with sessions.begin() as s:
        second, _ = await resolve_image(
            s,
            gift,
            ADDRESS,
            {"address": ADDRESS, "image": URL},
            at,
            cache_dir=tmp_path,
            metadata_version="changed",
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200, headers={"content-type": "image/png"}, content=png((0, 0, 255, 255))
                )
            ),
        )
        new, _ = await extract_features(s, second, cache_dir=tmp_path)
        assert old.id != new.id and old.payload["image_digest"] != new.payload["image_digest"]
    async with sessions() as s:
        assert (await visual_facts(s, [gift], cutoff))[0].image_digest == old.payload[
            "image_digest"
        ]
        assert (await visual_facts(s, [gift], utcnow()))[0].image_digest == new.payload[
            "image_digest"
        ]


async def test_latest_identity_conflict_blocks_image(evidence_storage, tmp_path):
    _, sessions, _ = evidence_storage
    gift, at = await seed(sessions)
    async with sessions.begin() as s:
        s.add(
            IdentityEvidence(
                canonical_gift_id=gift,
                source="getgems",
                source_gift_id=ADDRESS,
                status="CANONICAL_CONFLICT",
                origin_id="conflict",
                identity_version="test",
                identity_evidence={},
                observed_at=utcnow(),
                ingested_at=utcnow(),
            )
        )
    async with sessions.begin() as s:
        with pytest.raises(ValueError, match="identity_unverified"):
            await resolve_image(
                s,
                gift,
                ADDRESS,
                {"address": ADDRESS, "image": URL},
                at,
                cache_dir=tmp_path,
                transport=httpx.MockTransport(lambda r: pytest.fail("No image request")),
            )


async def test_concurrent_visual_requests_extract_once_and_late_conflict_is_causal(
    evidence_storage, tmp_path
):
    _, sessions, _ = evidence_storage
    gift, at = await seed(sessions)
    calls = []

    def respond(r):
        calls.append(r)
        return httpx.Response(200, headers={"content-type": "image/png"}, content=png())

    transport = httpx.MockTransport(respond)

    async def resolve():
        async with sessions.begin() as s:
            asset, _ = await resolve_image(
                s,
                gift,
                ADDRESS,
                {"address": ADDRESS, "image": URL},
                at,
                cache_dir=tmp_path,
                transport=transport,
            )
            descriptor, new = await extract_features(s, asset, cache_dir=tmp_path)
            return descriptor.id, new

    a, b = await asyncio.gather(resolve(), resolve())
    assert len(calls) == 1 and a[0] == b[0] and sum((a[1], b[1])) == 1
    cutoff = utcnow()
    async with sessions.begin() as s:
        s.add(
            IdentityEvidence(
                canonical_gift_id=gift,
                source="getgems",
                source_gift_id=ADDRESS,
                status="CANONICAL_CONFLICT",
                origin_id="later-conflict",
                identity_version="test",
                identity_evidence={},
                observed_at=utcnow(),
                ingested_at=utcnow(),
            )
        )
    async with sessions() as s:
        assert len(await visual_facts(s, [gift], cutoff)) == 1
        assert await visual_facts(s, [gift], utcnow()) == ()


async def test_decision_replay_immutable_separate_outcome_and_zero_mutation_api(evidence_storage):
    engine, sessions, _ = evidence_storage
    gift, at = await seed(sessions)
    key = uuid4()
    cutoff = utcnow()
    async with sessions.begin() as s:
        assert await append_artifact(
            s, key=key, kind="decision", gift_id=gift, payload={"score": "frozen"}, observed_at=at
        )
    async with sessions.begin() as s:
        assert not await append_artifact(
            s, key=key, kind="decision", gift_id=gift, payload={"score": "changed"}, observed_at=at
        )
        await append_artifact(
            s,
            key=uuid4(),
            kind="outcome",
            parent_id=key,
            payload={"sale": None},
            observed_at=utcnow(),
        )
    app = FastAPI()
    app.include_router(router(sessions))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        assert (
            await c.get(f"/flip/decisions/{key}", params={"as_of": cutoff.isoformat()})
        ).status_code == 404
        response = (await c.get(f"/flip/decisions/{key}")).json()
        assert response["decision"] == {"score": "frozen"} and len(response["outcomes"]) == 1
        assert (await c.get("/flip/decisions")).status_code == 200
        assert (await c.get(f"/flip/visual/{gift}")).json()[
            "IMAGE_RESOLUTION"
        ] == "NOT_RESOLVED_AT_CUTOFF"
        assert (await c.post("/flip/decisions")).status_code == 405
        assert (
            await c.get(
                "/flip/status", params={"as_of": (utcnow() + timedelta(days=1)).isoformat()}
            )
        ).status_code == 422
    async with sessions() as s:
        assert await s.scalar(select(func.count()).select_from(FlipArtifact)) == 2
    with pytest.raises(DBAPIError):
        async with engine.begin() as c:
            await c.execute(text("DELETE FROM flip_artifacts"))


async def test_compact_point_reader_preserves_asof_result_without_second_attribute_probe(seeded):
    from sqlalchemy import event

    from app.analytics.engine import View
    from app.repository import analytics_data
    from tests.test_analytics import AT

    engine, sessions, _, _ = seeded
    async with sessions() as s:
        baseline = await analytics_data(s, "42", "TON", AT)
    statements = []

    def capture(conn, cursor, statement, parameters, context, many):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        async with sessions() as s:
            compact = await analytics_data(s, "42", "TON", AT, compact_attributes=True)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)
    assert View(compact, "42", "TON", AT).current() == View(baseline, "42", "TON", AT).current()
    attribute_queries = [sql for sql in statements if "gift_attributes" in sql]
    assert len(attribute_queries) == 1 and "LATERAL" in attribute_queries[0]


async def test_fresh_attribute_scope_keeps_all_quotes_and_marks_stale_without_enrichment(seeded):
    from app.analytics.engine import View
    from app.repository import analytics_data
    from tests.test_analytics import AT

    _, sessions, _, _ = seeded
    async with sessions() as s:
        whole = await analytics_data(s, "42", "TON", AT, compact_attributes=True)
        fresh = await analytics_data(
            s, "42", "TON", AT, compact_attributes=True, attribute_stale_after_seconds=900
        )
    assert fresh.quotes == whole.quotes and fresh.scans == whole.scans
    key = View(whole, "42", "TON", AT).fresh[0].listing_id
    assert View(fresh, "42", "TON", AT).comparable(key) == View(whole, "42", "TON", AT).comparable(
        key
    )
