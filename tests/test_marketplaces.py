import copy
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.adapters.base import SourceUnavailable
from app.adapters.http import MarketHTTPError
from app.adapters.portals import PortalsAdapter
from app.adapters.tonnel import TonnelAdapter
from app.config import MarketScope, Settings

COLLECTION = "1234567890123456789"
SOURCE_COLLECTION = "00000000-0000-4000-8000-000000000001"
FIXTURES = Path(__file__).parent / "fixtures"
ADAPTERS = {"portals": PortalsAdapter, "tonnel": TonnelAdapter}


def rows(source):
    data = json.loads((FIXTURES / f"{source}-listings.json").read_text(encoding="utf-8-sig"))
    return data["results"] if source == "portals" else data


def response(source, values):
    return httpx.Response(200, json={"results": values} if source == "portals" else values)


def settings(source, **overrides):
    values: dict[str, Any] = {
        f"{source}_enabled": True,
        f"{source}_collections": [
            MarketScope(
                collection_id=COLLECTION,
                source_collection_id=SOURCE_COLLECTION,
                name="Synthetic Gift",
                mapping_evidence="synthetic fixture mapping",
            )
        ],
        "portals_auth_token": SecretStr("synthetic-secret"),
        "tonnel_auth_data": SecretStr("synthetic-secret"),
        "request_interval_seconds": 0,
        "max_retries": 0,
        "page_size": 2,
        "max_pages": 5,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def adapter(source, handler, **overrides):
    return ADAPTERS[source](settings(source, **overrides), transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("source", ADAPTERS)
async def test_disabled_never_calls_network(source):
    def handler(request):
        pytest.fail("Disabled source attempted network access")

    api = adapter(source, handler, **{f"{source}_enabled": False})
    assert await api.healthcheck() == "disabled"
    with pytest.raises(SourceUnavailable):
        await api.get_listings(COLLECTION)
    await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
async def test_verified_scope_request_and_normalization(source):
    def handler(request):
        assert request.url.scheme == "https"
        if source == "portals":
            assert request.url.host == "portal-market.com"
            assert request.method == "GET"
            assert request.url.path == "/api/nfts/search"
            assert request.url.params["collection_ids"] == SOURCE_COLLECTION
            assert request.url.params["exclude_bundled"] == "true"
            assert request.url.params["premarket_status"] == "without_premarket"
            assert request.url.params["status"] == "listed"
            assert request.headers["authorization"] == "synthetic-secret"
        else:
            assert request.url.host == "gifts2.tonnel.network"
            assert request.method == "POST"
            assert request.url.path == "/api/pageGifts"
            body = json.loads(request.content)
            filters = json.loads(body["filter"])
            assert body["page"] == 1
            assert filters["gift_name"] == "Synthetic Gift"
            assert filters["asset"] == "TON"
            assert set(filters) == {"price", "buyer", "asset", "gift_name"}
            assert body["price_range"] is None
            assert body["user_auth"] == "synthetic-secret"
        return response(source, rows(source))

    api = adapter(source, handler)
    batch = await api.get_listings(COLLECTION)
    assert not batch.complete
    assert batch.quality["error_code"] == "coverage_unverified"
    (item,) = batch.listings
    assert item.price == item.raw_price == item.price_ton == Decimal("1.123456789")
    assert item.currency == "TON"
    assert item.identity.canonical_key == f"telegram:collection:{COLLECTION}:number:42"
    assert item.identity.gift_id is None
    assert item.identity.telegram_slug is None
    assert item.identity.source_gift_id == (
        "synthetic-listing-1" if source == "portals" else "9001"
    )
    assert [attr.kind for attr in item.attributes] == ["model", "backdrop", "symbol"]
    assert item.attributes[0].name == "Synthetic Model"
    assert item.attributes[0].rarity_permille == 12
    assert all(attr.source_id.startswith("label:") for attr in item.attributes)
    assert "synthetic-secret" not in batch.model_dump_json()
    assert "private-seller" not in batch.model_dump_json()
    assert "not-a-telegram-id" not in batch.model_dump_json()
    assert item.provenance["mapping_evidence"] == "synthetic fixture mapping"
    collections = await api.get_collections()
    assert collections[0].id == COLLECTION
    await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
async def test_unconfigured_scope_and_trade_path_rejected(source):
    def handler(request):
        pytest.fail("Unconfigured operation attempted network access")

    api = adapter(source, handler)
    with pytest.raises(SourceUnavailable):
        await api.get_listings("99999")
    with pytest.raises(MarketHTTPError, match="endpoint_not_allowed"):
        await api.http.request("POST", "/api/buy")
    await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
@pytest.mark.parametrize("mode", ["empty", "pages", "cap", "duplicate", "malformed", "schema"])
async def test_pagination_is_always_incomplete(source, mode):
    calls = []
    original = rows(source)[0]

    def handler(request):
        calls.append(request)
        if mode == "empty":
            return response(source, [])
        if mode == "schema":
            return httpx.Response(200, json={"unexpected": []})
        if mode == "malformed":
            return response(
                source, [original, {"authData": "synthetic-secret"}] if len(calls) == 1 else []
            )
        if mode == "duplicate":
            return response(source, [original])
        if len(calls) == 1:
            return response(source, [original])
        return response(source, [])

    page_size = 2 if mode == "malformed" else 1
    api = adapter(source, handler, page_size=page_size, max_pages=1 if mode == "cap" else 3)
    batch = await api.get_listings(COLLECTION)
    assert batch.complete is False
    expected = {
        "empty": "coverage_unverified",
        "pages": "coverage_unverified",
        "cap": "page_cap",
        "duplicate": "unstable_pagination",
        "malformed": "malformed_records",
        "schema": "schema_changed",
    }
    assert batch.quality["error_code"] == expected[mode]
    assert len(batch.listings) == (0 if mode in ("empty", "schema") else 1)
    if mode == "duplicate":
        assert batch.quality["duplicates"] == 1
    if mode == "malformed":
        assert batch.quality["rejected"] >= 1
    if mode == "pages":
        assert len(calls) == 2
        if source == "portals":
            assert calls[1].url.params["offset"] == "1"
        else:
            assert json.loads(calls[1].content)["page"] == 2
    await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
@pytest.mark.parametrize("partial", [False, True])
async def test_401_no_retry_preserves_partial(source, partial):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if partial and calls == 1:
            return response(source, rows(source))
        return httpx.Response(401, text="synthetic-secret")

    api = adapter(source, handler, page_size=1, max_retries=3)
    if partial:
        batch = await api.get_listings(COLLECTION)
        assert len(batch.listings) == 1
        assert not batch.complete
        assert batch.quality["error_code"] == "access_denied"
    else:
        with pytest.raises(MarketHTTPError, match="access_denied"):
            await api.get_listings(COLLECTION)
    assert calls == (2 if partial else 1)
    await api.close()


@pytest.mark.parametrize(
    "source,patch",
    [
        ("portals", {"collection_id": "other"}),
        ("portals", {"status": "sold"}),
        ("portals", {"bundle_id": "bundle"}),
        ("portals", {"currency": "XTR"}),
        ("portals", {"premarket": True}),
        ("tonnel", {"name": "Other Gift"}),
        ("tonnel", {"asset": "XTR"}),
        ("tonnel", {"gift_id": -1}),
        ("tonnel", {"premarket": True}),
        ("tonnel", {"bundleData": {"id": "bundle"}}),
        ("tonnel", {"telegramMarketplace": True}),
        ("tonnel", {"buyer": "someone"}),
        ("tonnel", {"refunded": True}),
    ],
)
async def test_reject_wrong_scope_currency_and_unsupported_listing(source, patch):
    row = copy.deepcopy(rows(source)[0])
    row.update(patch)
    api = adapter(source, lambda request: response(source, [row]))
    batch = await api.get_listings(COLLECTION)
    assert not batch.listings
    assert batch.quality["rejected"] == 1
    expected = (
        "excluded_records"
        if source == "tonnel" and not ({"name", "gift_id"} & patch.keys())
        else "malformed_records"
    )
    assert batch.quality["error_code"] == expected
    assert not batch.complete
    await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
@pytest.mark.parametrize("bad_price", ["NaN", "Infinity", "-1", True, "0.0000000001"])
async def test_reject_inexact_or_invalid_price(source, bad_price):
    row = rows(source)[0]
    row["price"] = bad_price
    api = adapter(source, lambda request: response(source, [row]))
    batch = await api.get_listings(COLLECTION)
    assert batch.quality["rejected"] == 1
    assert not batch.listings
    await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
async def test_page_failure_keeps_already_observed_listings(source):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return response(source, rows(source))
        return httpx.Response(200, content=b"<html>synthetic-secret</html>")

    api = adapter(source, handler, page_size=1)
    batch = await api.get_listings(COLLECTION)
    assert len(batch.listings) == 1
    assert batch.quality["error_code"] == "invalid_json"
    assert not batch.complete
    assert "synthetic-secret" not in batch.model_dump_json()
    await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
async def test_oversize_page_is_rejected_before_normalizing(source):
    api = adapter(source, lambda request: response(source, rows(source) * 3), page_size=2)
    batch = await api.get_listings(COLLECTION)
    assert not batch.listings
    assert batch.quality["error_code"] == "schema_changed"
    assert not batch.complete
    await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
@pytest.mark.parametrize(
    "failure",
    [
        "access_denied",
        "rate_limited",
        "invalid_json",
        "schema_changed",
        "transport_error",
        "unstable_pagination",
    ],
)
async def test_rejected_record_does_not_mask_mid_scan_failure(source, failure):
    calls = 0
    original = rows(source)[0]

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return response(source, [original, {"malformed": True}])
        if failure == "access_denied":
            return httpx.Response(401, text="synthetic-secret")
        if failure == "rate_limited":
            return httpx.Response(429, headers={"Retry-After": "60"})
        if failure == "invalid_json":
            return httpx.Response(200, content=b"<html>synthetic-secret</html>")
        if failure == "schema_changed":
            return httpx.Response(200, json={"unexpected": []})
        if failure == "transport_error":
            raise httpx.ConnectError("synthetic-secret", request=request)
        return response(source, [original, original])

    api = adapter(source, handler, page_size=2)
    try:
        batch = await api.get_listings(COLLECTION)
        assert calls == 2
        assert len(batch.listings) == 1
        assert batch.quality["rejected"] == 1
        assert batch.quality["error_code"] == failure
        assert not batch.complete
        assert "synthetic-secret" not in batch.model_dump_json()
    finally:
        await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
async def test_rejected_record_at_page_cap_reports_malformed_records(source):
    api = adapter(
        source,
        lambda request: response(source, [rows(source)[0], {"malformed": True}]),
        page_size=2,
        max_pages=1,
    )
    try:
        batch = await api.get_listings(COLLECTION)
        assert batch.quality["error_code"] == "malformed_records"
        assert batch.quality["rejected"] == 1
        assert len(batch.listings) == 1
        assert not batch.complete
    finally:
        await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
@pytest.mark.parametrize("serial", [2_147_483_648, "999999999999999999999999999999"])
async def test_serial_outside_database_integer_range_is_rejected(source, serial):
    row = rows(source)[0]
    row["external_collection_number" if source == "portals" else "gift_num"] = serial
    api = adapter(source, lambda request: response(source, [row]))
    try:
        batch = await api.get_listings(COLLECTION)
        assert not batch.listings
        assert batch.quality["rejected"] == 1
        assert batch.quality["error_code"] == "malformed_records"
        assert not batch.complete
    finally:
        await api.close()


@pytest.mark.parametrize("source", ADAPTERS)
async def test_largest_database_integer_serial_is_retained(source):
    row = rows(source)[0]
    row["external_collection_number" if source == "portals" else "gift_num"] = 2_147_483_647
    api = adapter(source, lambda request: response(source, [row]))
    try:
        batch = await api.get_listings(COLLECTION)
        assert len(batch.listings) == 1
        assert batch.listings[0].identity.number == 2_147_483_647
        assert batch.quality["rejected"] == 0
    finally:
        await api.close()


async def test_tonnel_native_gift_id_is_not_limited_by_canonical_serial_range():
    row = rows("tonnel")[0]
    row["gift_id"] = 9_223_372_036_854_775_807
    api = adapter("tonnel", lambda request: response("tonnel", [row]))
    try:
        batch = await api.get_listings(COLLECTION)
        assert len(batch.listings) == 1
        item = batch.listings[0]
        assert item.identity.source_gift_id == str(row["gift_id"])
        assert item.source_listing_id == str(row["gift_id"])
        assert item.identity.number == 42
        assert batch.quality["rejected"] == 0
    finally:
        await api.close()


@pytest.mark.parametrize("field", ["underLoan", "auction", "dutchAuctionData", "premarketData"])
@pytest.mark.parametrize("sanitized", [False, True])
async def test_tonnel_special_scope_cannot_become_plain_quote_after_sanitization(field, sanitized):
    from app.adapters.response_import import sanitize_tonnel_row

    row = rows("tonnel")[0]
    row[field] = True if field == "underLoan" else {"owner": "private-seller"}
    if sanitized:
        row = sanitize_tonnel_row(row)
    api = adapter("tonnel", lambda request: response("tonnel", [row]))
    try:
        batch = await api.get_listings(COLLECTION)
        assert not batch.listings
        assert batch.quality["rejected"] == 1
        assert batch.quality["error_code"] == "excluded_records"
        assert not batch.complete
    finally:
        await api.close()
