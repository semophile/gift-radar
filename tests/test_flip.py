"""Deterministic flip/visual primitives and strict knowledge-time boundaries."""

import io
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from PIL import Image

from app.adapters.gift_imagery import fetch_image, image_url
from app.analytics.models import Dataset
from app.flip.engine import evaluate
from app.flip.evidence import comparable_sales, known_facts, wash_risk
from app.flip.features import serial_features, visual_features, visual_neighbors
from app.flip.models import FlipPolicy, SaleFact, VisualFact
from app.flip.visual import describe
from tests.test_analytics import AT, target

D = Decimal


def data():
    return Dataset.model_validate_json(
        Path("tests/fixtures/analytics-observations.json").read_text()
    )


def fact(n=1, **updates):
    return SaleFact(
        **{
            "evidence_id": str(n),
            "logical_id": str(n),
            "gift_id": f"gift{n}",
            "collection_id": "42",
            "source": "getgems",
            "event_at": AT - timedelta(hours=1),
            "observed_at": AT - timedelta(minutes=1),
            "ingested_at": AT - timedelta(minutes=1),
            "identity_known_at": AT - timedelta(minutes=1),
            "currency": "TON",
            "price": D(10),
            "evidence_type": "provider_claim",
            "attributes": {"model": "A", "backdrop": "B"},
            "attributes_known_at": AT - timedelta(minutes=1),
            **updates,
        }
    )


def visual(gift="gift1", **updates):
    features = visual_features([(255, 50, 0)] * 4)
    return VisualFact(
        **{
            "gift_id": gift,
            "observed_at": AT,
            "ingested_at": AT,
            "image_digest": "a" * 64,
            "image_source_evidence_id": "synthetic",
            "vector": features["vector"],
            "features": features,
            **updates,
        }
    )


def png(color=(255, 50, 0, 255)):
    output = io.BytesIO()
    Image.new("RGBA", (16, 16), color).save(output, format="PNG")
    return output.getvalue()


def test_provider_claim_never_enters_execution_fair_value():
    x = data()
    result = evaluate(x, target(x).listing_id, AT, facts=tuple(fact(n) for n in range(3)))
    assert result["fair_value"]["median"] is None
    assert result["comparables"]["groups"]["verified_price"]["summary"] is None
    assert result["comparables"]["groups"]["provider_claim"]["summary"]["p50"] == 10
    assert result["economics"]["actual_net_edge"] is None


def test_recency_and_evidence_tiers_never_pool():
    rows = (
        fact(1),
        fact(2, event_at=AT - timedelta(days=30)),
        fact(3, attributes={"model": "Z"}),
        fact(4, evidence_type="execution", execution_price_verified=True, price=D(12)),
    )
    result = comparable_sales(
        rows, "target", {"model": "A", "backdrop": "B"}, "TON", AT, FlipPolicy()
    )
    assert result["items"][0]["recency_weight"] > result["items"][1]["recency_weight"]
    assert result["groups"]["provider_claim"]["tiers"]["A"]["count"] == 2
    assert result["groups"]["verified_price"]["tiers"]["A"]["count"] == 1


def test_extreme_sale_retained_and_marked_outlier():
    rows = tuple(fact(n, price=D(p)) for n, p in enumerate((10, 11, 12, 100000)))
    r = comparable_sales(rows, "target", {"model": "A", "backdrop": "B"}, "TON", AT, FlipPolicy())
    summary = r["groups"]["provider_claim"]["summary"]
    assert summary["p50"] == 11 and summary["outlier_count"] == 1
    assert len(r["items"]) == 4 and r["items"][-1]["suspicious_outlier"]


@pytest.mark.parametrize("clock", ["observed_at", "ingested_at"])
def test_late_evidence_is_unavailable(clock):
    row = fact().model_copy(update={clock: AT + timedelta(seconds=1)})
    assert known_facts((row,), AT) == []


def test_late_identity_and_attributes_not_even_in_manifest():
    f = fact(identity_known_at=AT + timedelta(hours=1), attributes_known_at=AT + timedelta(hours=1))
    at = known_facts((f,), AT)[0]
    assert at.gift_id is None and at.identity_known_at is None
    assert at.attributes == {} and at.attributes_known_at is None
    assert wash_risk((f,), "gift1", AT)["risk_score"] is None


def test_future_visual_or_attribute_cannot_change_decision():
    x = data()
    q = target(x)
    before = evaluate(x, q.listing_id, AT)
    f = visual(q.gift_id, ingested_at=AT + timedelta(seconds=1))
    a = x.attributes[0].model_copy(
        update={"name": "future", "ingested_at": AT + timedelta(seconds=1)}
    )
    after = evaluate(
        x.model_copy(update={"attributes": (*x.attributes, a)}), q.listing_id, AT, visuals=(f,)
    )
    assert after == before


def test_late_identity_proof_cannot_change_historical_decision():
    x = data()
    q = target(x)
    late = q.model_copy(
        update={"identity_verified": True, "identity_verified_at": AT + timedelta(seconds=1)}
    )
    unknown = q.model_copy(update={"identity_verified": False, "identity_verified_at": None})
    quotes = tuple(a for a in x.quotes if a is not q)
    a = evaluate(x.model_copy(update={"quotes": (*quotes, late)}), q.listing_id, AT)
    b = evaluate(x.model_copy(update={"quotes": (*quotes, unknown)}), q.listing_id, AT)
    assert a == b


def test_partial_stale_identity_and_fee_unknown_stay_explicit():
    x = data()
    q = target(x)
    result = evaluate(x, q.listing_id, AT)
    assert result["competition"]["partial_coverage"]
    assert result["economics"]["actual_fees"] is None
    assert result["opportunity"]["decision"] == "WATCH"
    assert not result["execution_eligibility"]["eligible"]
    assert "LIQUIDITY_UNAVAILABLE" in result["execution_eligibility"]["blockers"]
    assert result["funnel"][0]["stage"] == "DISCOVERED"
    assert result["funnel"][-1]["stage"] == "WATCH_ELIGIBLE"
    assert result["execution_funnel"][-1]["stage"] == "REJECTED"
    assert not result["trading_enabled"] and not result["paper_entry_created"]
    assert result["visual"]["IMAGE_RESOLUTION"] == "NOT_RESOLVED_AT_CUTOFF"


@pytest.mark.parametrize("case", ["stale", "unverified", "no_discount", "outlier"])
def test_research_watch_never_bypasses_quote_quality_or_price_thresholds(case):
    x = data()
    q = target(x)
    at = AT + timedelta(seconds=901) if case == "stale" else AT
    updates = {
        "unverified": {"identity_verified": False, "identity_verified_at": None},
        "no_discount": {"price": D(110)},
        "outlier": {"price": D(100000)},
    }.get(case, {})
    changed = q.model_copy(update=updates)
    x = x.model_copy(update={"quotes": tuple(changed if a is q else a for a in x.quotes)})
    result = evaluate(x, q.listing_id, at)
    assert result["opportunity"]["decision"] == "SKIP"
    assert not result["execution_eligibility"]["eligible"]
    assert not result["paper_entry_created"] and not result["trading_enabled"]


def test_future_quote_cannot_create_research_watch():
    x = data()
    q = target(x)
    before = evaluate(x, q.listing_id, AT)
    future = q.model_copy(
        update={
            "price": D(1),
            "observed_at": AT + timedelta(seconds=1),
            "ingested_at": AT + timedelta(seconds=1),
        }
    )
    after = evaluate(x.model_copy(update={"quotes": (*x.quotes, future)}), q.listing_id, AT)
    assert before["opportunity"] == after["opportunity"]


def test_hypothetical_fees_do_not_become_real_fees():
    x = data()
    q = target(x)
    r = evaluate(
        x,
        q.listing_id,
        AT,
        policy=FlipPolicy(hypothetical_fee_fraction=D(".05"), hypothetical_flat_cost=D(1)),
    )
    assert r["economics"]["hypothetical_costs"] is not None
    assert r["economics"]["actual_net_edge"] is None


@pytest.mark.parametrize(
    "number,pattern",
    [
        (1111, "quad_repeated"),
        (1234, "ascending"),
        (4321, "descending"),
        (1221, "palindrome"),
        (1212, "alternating"),
        (500, "round_number"),
    ],
)
def test_serial_patterns_not_monetary_premiums(number, pattern):
    r = serial_features(number)
    assert pattern in r["patterns"] and r["estimated_premium"] is None


def test_wash_flags_dedup_and_unknown():
    events = (
        fact(
            1, evidence_type="execution", gift_id="x", seller_fingerprint="a", buyer_fingerprint="b"
        ),
        fact(
            2,
            evidence_type="execution",
            gift_id="x",
            seller_fingerprint="b",
            buyer_fingerprint="a",
            event_at=AT - timedelta(minutes=30),
        ),
    )
    r = wash_risk(events, "x", AT)
    assert "OWNERSHIP_LOOP" in r["reasons"] and r["risk_score"] is not None
    assert wash_risk((*events, *events), "x", AT) == r
    assert wash_risk((fact(),), "gift1", AT)["risk_score"] is None


def test_visual_decode_deterministic_not_beauty():
    a = describe(png())
    b = describe(png())
    assert a == b and len(a["vector"]) == 32
    assert a["estimated_aesthetic_premium"] is None and a["color_harmony"] is None
    assert a["segmentation"].startswith("UNAVAILABLE")
    with pytest.raises(ValueError):
        describe(png((0, 0, 0, 0)))


def test_visual_neighbors_known_at_versioned_and_deterministic():
    a, b, c = visual("a"), visual("b"), visual("c", ingested_at=AT + timedelta(seconds=1))
    result = visual_neighbors(a, (c, b), AT)
    assert len(result) == 1 and result[0]["gift_id"] == "b"
    assert result[0]["cosine_similarity"] == pytest.approx(1)
    assert visual_neighbors(a, (b.model_copy(update={"embedding_version": "different"}),), AT) == []


@pytest.mark.parametrize(
    "url",
    [
        "http://i.getgems.io/a.png",
        "https://evil.test/a.png",
        "https://i.getgems.io@127.0.0.1/a.png",
        "https://i.getgems.io/a?token=secret",
        "https://i.getgems.io:444/a.png",
    ],
)
def test_image_origin_allowlist(url):
    with pytest.raises(ValueError):
        image_url(url)


async def test_image_transport_no_auth_and_no_redirects():
    requests = []

    def handle(r):
        requests.append(r)
        assert not any(k in r.headers for k in ("authorization", "cookie", "x-api-key"))
        return httpx.Response(200, headers={"content-type": "image/png"}, content=png())

    assert await fetch_image("https://i.getgems.io/a.png", httpx.MockTransport(handle)) == png()
    assert len(requests) == 1
    with pytest.raises(ValueError):
        await fetch_image(
            "https://i.getgems.io/a",
            httpx.MockTransport(
                lambda r: httpx.Response(302, headers={"location": "https://evil.test"})
            ),
        )
