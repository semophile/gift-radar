from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.getgems_flow.context import applicable_offers, fee_context
from app.getgems_flow.metrics import Candidate

T = datetime(2026, 10, 19, tzinfo=UTC)
C = Candidate("collection", "asset", "TON", Decimal("2"), T, T, model="Courage")


def data(**changes):
    return dict(
        currency="TON",
        fullPrice="1000000000",
        profitPrice="980000000",
        feePrice="20000000",
        royaltyPrice="0",
        offerAddress="offer",
        collectionAddress="collection",
        nftAddress=None,
        isCollectionOffer=True,
        isOffchain=True,
        purchasedQuantity=0,
        maxQuantity=1,
        finishAt=int((T + timedelta(days=1)).timestamp() * 1000),
        **changes,
    )


def row(changes=None, *, at=T, ident="evidence"):
    value = data()
    value.update(changes or {})
    return SimpleNamespace(
        id=ident,
        payload={"data": value},
        source_collection_id=value["collectionAddress"],
        source_asset_id=value["nftAddress"],
        observed_at=at,
        ingested_at=at,
    )


def context(rows, **kwargs):
    return applicable_offers(rows, C, T, 60, is_offchain=True, **kwargs)


def test_exact_fee_algebra_and_listing_net_are_separate():
    fees = fee_context(data())
    assert fees["status"] == "VERIFIED"
    assert fees["buyer_paid"] == Decimal("1")
    assert fees["seller_net"] == Decimal(".98")
    listing = fee_context(
        dict(
            currency="TON",
            fullPrice="1000000000",
            marketplaceFee="20000000",
            royaltyAmount="30000000",
        ),
        listing=True,
    )
    assert listing["seller_net"] == Decimal(".95")
    assert listing["historical_sale_fee_inferred"] is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("profitPrice", None),
        ("feePrice", True),
        ("royaltyPrice", "-1"),
        ("feePrice", "NaN"),
        ("fullPrice", "0.1"),
        ("fullPrice", "Infinity"),
        ("fullPrice", 0),
    ],
)
def test_bad_component_never_defaults_to_zero(field, value):
    payload = data()
    payload[field] = value
    assert fee_context(payload)["status"] != "VERIFIED"
    assert fee_context(payload)["seller_net"] is None


def test_contradiction_currency_and_extreme_exactness():
    payload = data()
    payload["profitPrice"] = "1"
    assert fee_context(payload)["status"] == "CONFLICT"
    payload["currency"] = "GRAM"
    assert fee_context(payload)["buyer_paid"] is None
    payload.update(
        currency="TON",
        fullPrice="1" + "0" * 100,
        profitPrice="9" * 100,
        feePrice="1",
        royaltyPrice="0",
    )
    assert fee_context(payload)["status"] == "VERIFIED"


def test_current_partial_offer_is_never_sale():
    result = context([row()])
    assert result["count_observed_applicable"] == 1
    assert result["coverage_complete"] is False
    assert result["items"][0]["evidence_id"] == "evidence"
    assert result["items"][0]["execution_confirmed"] is False
    assert result["best_seller_net"] == Decimal(".98")


@pytest.mark.parametrize(
    "changes",
    [
        {"finishAt": int(T.timestamp())},
        {"finishAt": True},
        {"finishAt": int(T.timestamp() * 1000)},
        {"purchasedQuantity": True},
        {"maxQuantity": float("nan")},
        {"maxQuantity": 0.5},
        {"purchasedQuantity": 1},
        {"isCollectionOffer": None},
        {"isCompleted": True},
        {"isOffchain": False},
        {"nftAddress": "wrong"},
        {"currency": "USD"},
        {"attributes": None},
        {"attributes": [{"trait": "Color", "values": ["red"]}]},
        {"attributes": [{"trait": "Model", "values": []}]},
        {"attributes": [{"trait": "Symbol", "values": ["cat"]}]},
        {"attributes": [{"trait": "Model", "values": ["other"]}]},
        {
            "attributes": [
                {"trait": "Model", "values": ["Courage"]},
                {"trait": "Model", "values": ["Courage"]},
            ]
        },
    ],
)
def test_strict_unknown_or_mismatch_rejected(changes):
    assert not context([row(changes)])["items"]


def test_restrictions_conjunction_and_value_disjunction():
    changes = {
        "attributes": [
            {"trait": "Model", "values": ["other", "Courage"]},
            {"trait": "Symbol", "values": ["cat"]},
        ]
    }
    assert context([row(changes)], attributes={"Model": "Courage", "Symbol": "cat"})["items"]
    assert not context([row(changes)], attributes={"Model": "Courage", "Symbol": "dog"})["items"]


def test_nft_scope_exact_asset_and_provenance():
    value = row({"isCollectionOffer": False, "nftAddress": "asset"})
    assert context([value])["items"]
    value.source_asset_id = "wrong"
    assert not context([value])["items"]


@pytest.mark.parametrize(
    "correction", [{"currency": "USD"}, {"collectionAddress": "different"}, {"isCompleted": True}]
)
def test_latest_correction_suppresses_old_even_changed_identity_or_currency(correction):
    old = row(at=T - timedelta(seconds=10), ident="old")
    assert not context([old, row(correction)])["items"]


def test_asof_future_and_stale():
    assert not context([row(at=T + timedelta(seconds=1))])["items"]
    assert not context([row(at=T - timedelta(seconds=61))])["items"]
    value = row()
    value.event_at = T + timedelta(seconds=1)
    assert not context([value])["items"]
    value = row()
    value.ingested_at = T - timedelta(seconds=1)
    assert not context([value])["items"]
