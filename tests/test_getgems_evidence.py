"""Provider facts never turn transfers/disappearance into executable sale labels."""

from datetime import timedelta

import pytest

from app.domain import utcnow
from app.getgems import digest, event_time, history_fact, metadata_fact, quote_fact

NFT = "EQ" + "A" * 46
COLLECTION = "EQ" + "B" * 46


def event(at, kind="sold", *, offchain=False):
    occurred = at - timedelta(hours=1)
    return {
        "address": NFT,
        "collectionAddress": COLLECTION,
        "name": "Fresh Socks #42",
        "time": occurred.isoformat(),
        "timestamp": int(occurred.timestamp() * 1000),
        "lt": "12345",
        "hash": "a" * 64,
        "isOffchain": offchain,
        "typeData": {
            "type": kind,
            "price": "5.25",
            "priceNano": "5250000000",
            "currency": "TON",
            "oldOwner": "private-owner",
            "newOwner": "private-owner-two",
        },
        "ownerAddress": "private-owner",
        "authorization": "private-key",
    }


@pytest.mark.parametrize(
    "kind", ["sold", "transfer", "mint", "cancelSale", "putUpForAuction", "bundleSale"]
)
def test_history_classification_has_no_execution_or_label_inference(kind):
    at = utcnow()
    fact = history_fact(event(at, kind), at, "/v1/nfts/history/gifts")
    assert fact["kind"] == "history_" + kind
    assert fact["payload"]["execution_confirmed"] is False
    assert fact["payload"]["learning_sale_label_eligible"] is False
    assert "private-owner" not in str(fact)
    assert "private-key" not in str(fact)


def test_same_event_ref_replay_is_stable_across_poll_times():
    at = utcnow()
    row = event(at)
    first = history_fact(row, at, "/v1/nfts/history/gifts")
    repeated = history_fact(row, at + timedelta(minutes=2), "/v1/nft/history/" + NFT)
    assert first["record_key"] == repeated["record_key"]
    assert first["observed_at"] != repeated["observed_at"]


def test_provider_correction_is_preserved_as_revision_not_new_sale():
    at = utcnow()
    row = event(at)
    first = history_fact(row, at, "/v1/nfts/history/gifts")
    row["typeData"]["price"] = "5.3"
    row["typeData"]["priceNano"] = "5300000000"
    corrected = history_fact(row, at, "/v1/nfts/history/gifts")
    assert first["record_key"] != corrected["record_key"]
    assert first["payload"]["provider_event_key"] == corrected["payload"]["provider_event_key"]


def test_weak_event_id_price_correction_not_counted_as_second_sale():
    at = utcnow()
    row = event(at)
    row.pop("hash")
    first = history_fact(row, at, "/v1/nfts/history/gifts")
    row["typeData"]["priceNano"] = "6000000000"
    row["typeData"]["price"] = "6"
    corrected = history_fact(row, at, "/v1/nfts/history/gifts")
    assert first["payload"]["weak_event_identity"] is True
    assert first["payload"]["provider_event_key"] == corrected["payload"]["provider_event_key"]
    assert first["record_key"] != corrected["record_key"]


def test_future_or_inconsistent_source_clock_rejected():
    at = utcnow()
    row = event(at)
    row["timestamp"] += 1000
    with pytest.raises(ValueError, match="disagrees"):
        event_time(row, at)
    row = event(at)
    row["time"] = (at + timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError, match="clock"):
        event_time(row, at)


def test_unknown_types_and_missing_dates_rejected():
    at = utcnow()
    with pytest.raises(ValueError):
        history_fact(event(at, "disappeared"), at, "/v1/nfts/history/gifts")
    row = event(at)
    row.pop("time")
    with pytest.raises(ValueError):
        history_fact(row, at, "/v1/nfts/history/gifts")


def test_auction_and_non_ton_raw_quotes_preserved_without_valuation():
    at = utcnow()
    row = {
        "address": NFT,
        "collectionAddress": COLLECTION,
        "sale": {"type": "Auction", "currency": "USDT", "fullPrice": "5000000"},
        "ownerAddress": "private",
    }
    fact = quote_fact(row, at, "/v1/nfts/offchain/on-sale/gifts", "listing_quote", 7)
    assert fact["payload"]["data"]["sale"]["type"] == "Auction"
    assert fact["payload"]["data"]["sale"]["currency"] == "USDT"
    assert fact["payload"]["learning_sale_label_eligible"] is False
    assert "private" not in str(fact)
    assert (
        fact["record_key"]
        == quote_fact(row, at, "/v1/nfts/offchain/on-sale/gifts", "listing_quote", 7)["record_key"]
    )
    assert (
        fact["record_key"]
        != quote_fact(row, at, "/v1/nfts/offchain/on-sale/gifts", "listing_quote", 8)["record_key"]
    )


def test_provider_aggregate_is_labelled_and_no_owners_are_saved():
    at = utcnow()
    body = {
        "floorPriceNano": "4000000000",
        "totalVolumeSold": "100",
        "ownerAddress": "private-owner",
        "cookies": "private-cookie",
    }
    fact = metadata_fact(
        body, COLLECTION, at, "/v1/collection/stats/" + COLLECTION, "collection_stats", 1
    )
    assert (
        fact["payload"]["aggregate_basis"]
        == "provider_reported_aggregate_not_verified_market_volume"
    )
    assert "private" not in str(fact)
    assert digest(body) != fact["record_key"]


def test_metadata_shape_drift_never_preserves_owner_or_auth_url():
    at = utcnow()
    body = {
        "holders": {"address": "private-owner", "name": "private-name"},
        "attributes": [
            {
                "traitType": "Model",
                "values": [{"value": "https://evil.test/?initData=private-key", "count": True}],
            }
        ],
    }
    fact = metadata_fact(
        body, COLLECTION, at, "/v1/collection/attributes/" + COLLECTION, "collection_attributes", 1
    )
    assert fact["payload"]["data"]["holders"] is None
    assert "private" not in str(fact)
