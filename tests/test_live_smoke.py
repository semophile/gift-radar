import copy
import json
from datetime import datetime
from decimal import Decimal

import httpx
import pytest

from app.adapters.http import MarketHTTPError, ReadOnlyHTTP, safe_response_headers
from app.adapters.live_smoke import sanitize_portals_response, sanitize_portals_row
from app.adapters.portals import PortalsAdapter
from app.config import MarketScope, Settings

SOURCE_ID = "00000000-0000-4000-8000-000000000001"
COLLECTION_ID = "00000000-0000-4000-8000-000000000002"
PRIVATE = "DO_NOT_KEEP_SYNTHETIC_CREDENTIAL_OR_PROFILE"


def listing(**updates):
    row = {
        "id": SOURCE_ID,
        "collection_id": COLLECTION_ID,
        "external_collection_number": 42,
        "status": "listed",
        "price": Decimal("1.123456789"),
        "listed_at": "2026-10-11T02:00:00Z",
        "bundle_id": None,
        "attributes": [
            {"type": "model", "value": "Synthetic Model", "rarity_per_mille": 12},
            {"type": "backdrop", "value": "Synthetic Blue"},
            {"type": "symbol", "value": "Synthetic Star"},
        ],
    }
    row.update(updates)
    return row


def test_sanitizer_whitelists_nested_data_without_mutating_original():
    original = listing(
        seller=PRIVATE,
        owner={"id": 123, "name": PRIVATE},
        user_auth=PRIVATE,
        authData=PRIVATE,
        tg_id=PRIVATE,
        name=PRIVATE,
        photo_url=f"https://example.invalid/{PRIVATE}",
        animation_url=f"https://example.invalid/{PRIVATE}",
        cookies={"session": PRIVATE},
        headers={"Authorization": PRIVATE},
    )
    original["attributes"][0].update(owner_id=123, authData=PRIVATE, nested={"cookie": PRIVATE})
    before = copy.deepcopy(original)

    clean = sanitize_portals_row(original)

    assert original == before
    assert clean["id"] == SOURCE_ID
    assert clean["collection_id"] == COLLECTION_ID
    assert clean["external_collection_number"] == 42
    assert clean["status"] == "listed"
    assert clean["price"] == "1.123456789"
    assert PRIVATE not in json.dumps(clean)
    assert set(clean) <= {
        "id",
        "collection_id",
        "external_collection_number",
        "status",
        "price",
        "listed_at",
        "bundle_id",
        "attributes",
    }
    assert all(set(attr) <= {"type", "value", "rarity_per_mille"} for attr in clean["attributes"])
    assert [attr["type"] for attr in clean["attributes"]] == ["model", "backdrop", "symbol"]


@pytest.mark.parametrize("field", ["id", "collection_id", "bundle_id"])
@pytest.mark.parametrize("value", ["not-a-source-uuid", "", 123, True, {}, []])
def test_sanitizer_rejects_non_uuid_source_identifiers(field, value):
    with pytest.raises(ValueError):
        sanitize_portals_row(listing(**{field: value}))


@pytest.mark.parametrize("value", [0, -1, True, 1.5, Decimal("1.5"), "42", None, {}])
def test_sanitizer_rejects_invalid_collectible_serial(value):
    with pytest.raises(ValueError):
        sanitize_portals_row(listing(external_collection_number=value))


@pytest.mark.parametrize("value", [2_147_483_648, 10**40])
def test_sanitizer_rejects_collectible_serial_outside_database_integer_range(value):
    with pytest.raises(ValueError):
        sanitize_portals_row(listing(external_collection_number=value))


def test_sanitizer_preserves_largest_database_integer_serial():
    clean = sanitize_portals_row(listing(external_collection_number=2_147_483_647))
    assert clean["external_collection_number"] == 2_147_483_647
    assert type(clean["external_collection_number"]) is int


@pytest.mark.parametrize("value", [True, 0, 1, "false", "true", None, {}, []])
def test_sanitizer_rejects_premarket_listing_or_malformed_flag(value):
    with pytest.raises(ValueError):
        sanitize_portals_row(listing(premarket=value))


@pytest.mark.parametrize("value", [True, False, 0, 1, "all", "listed", "", {}, []])
def test_sanitizer_rejects_premarket_or_malformed_status(value):
    with pytest.raises(ValueError):
        sanitize_portals_row(listing(premarket_status=value))


@pytest.mark.parametrize(
    "flags",
    [
        {},
        {"premarket": False},
        {"premarket_status": None},
        {"premarket_status": "without_premarket"},
        {"premarket": False, "premarket_status": None},
        {"premarket": False, "premarket_status": "without_premarket"},
    ],
)
async def test_sanitizer_preserves_supported_scope_flags_for_adapter_replay(flags):
    row = listing(**flags)
    original = copy.deepcopy(row)
    clean = sanitize_portals_row(row)
    assert row == original
    for key in ("premarket", "premarket_status"):
        assert (key in clean) == (key in flags)
        if key in flags:
            assert clean[key] == flags[key]
            assert type(clean[key]) is type(flags[key])
    scope = MarketScope(
        collection_id="1234567890123456789",
        source_collection_id=COLLECTION_ID,
        name="Synthetic Gift",
        mapping_evidence="synthetic fixture mapping",
    )
    adapter = PortalsAdapter(Settings(_env_file=None, portals_collections=[scope]))
    observed_at = datetime.fromisoformat("2026-10-11T02:00:00+00:00")
    try:
        assert adapter.normalize(clean, scope, observed_at) == adapter.normalize(
            original, scope, observed_at
        )
    finally:
        await adapter.close()


@pytest.mark.parametrize("flags", [{"premarket": True}, {"premarket_status": "listed"}])
async def test_sanitizer_cannot_make_an_unsupported_premarket_listing_replayable(flags):
    row = listing(**flags)
    scope = MarketScope(
        collection_id="1234567890123456789",
        source_collection_id=COLLECTION_ID,
        name="Synthetic Gift",
        mapping_evidence="synthetic fixture mapping",
    )
    adapter = PortalsAdapter(Settings(_env_file=None, portals_collections=[scope]))
    observed_at = datetime.fromisoformat("2026-10-11T02:00:00+00:00")
    try:
        with pytest.raises(ValueError):
            adapter.normalize(row, scope, observed_at)
        with pytest.raises(ValueError):
            sanitize_portals_row(row)
    finally:
        await adapter.close()


@pytest.mark.parametrize("value", ["unlisted", "sold", "", None, True])
def test_sanitizer_rejects_non_listing_status(value):
    with pytest.raises(ValueError):
        sanitize_portals_row(listing(status=value))


@pytest.mark.parametrize(
    "value",
    [True, 1.234, "NaN", "Infinity", "-0.01", "1.0000000001", "1e29", {}, None],
)
def test_sanitizer_rejects_inexact_or_invalid_price(value):
    with pytest.raises(ValueError):
        sanitize_portals_row(listing(price=value))


@pytest.mark.parametrize("value", ["0", 1, Decimal("0.000000001")])
def test_sanitizer_preserves_exact_price_as_json_string(value):
    clean = sanitize_portals_row(listing(price=value))
    assert isinstance(clean["price"], str)
    assert Decimal(clean["price"]) == Decimal(value)
    json.dumps(clean)


def test_sanitizer_preserves_aware_timestamp():
    clean = sanitize_portals_row(listing(listed_at="2026-10-11T05:00:00+03:00"))
    timestamp = datetime.fromisoformat(clean["listed_at"].replace("Z", "+00:00"))
    assert timestamp.tzinfo is not None
    assert timestamp == datetime.fromisoformat("2026-10-11T02:00:00+00:00")


@pytest.mark.parametrize("field", ["id", "collection_id", "price", "attributes"])
def test_sanitizer_rejects_missing_required_fields_with_validation_error(field):
    row = listing()
    del row[field]
    with pytest.raises(ValueError):
        sanitize_portals_row(row)


@pytest.mark.parametrize("field", ["listed_at", "unlocks_at"])
@pytest.mark.parametrize("value", [1791684000, Decimal("1791684000")])
def test_sanitizer_rejects_numeric_timestamps_without_source_contract(field, value):
    with pytest.raises(ValueError):
        sanitize_portals_row(listing(**{field: value}))


def test_sanitizer_keeps_optional_timestamp_presence_without_inventing_one():
    row = listing(listed_at=None)
    assert sanitize_portals_row(row)["listed_at"] is None
    del row["listed_at"]
    assert "listed_at" not in sanitize_portals_row(row)


@pytest.mark.parametrize("field", ["currency", "asset"])
def test_sanitizer_preserves_explicit_ton_only(field):
    assert sanitize_portals_row(listing(**{field: "TON"}))[field] == "TON"
    for unsupported in ("XTR", "USD", "ton", True, None):
        with pytest.raises(ValueError):
            sanitize_portals_row(listing(**{field: unsupported}))


def test_sanitizer_canonicalizes_uuids_without_replacing_source_ids():
    uppercase = "ABCDEFAB-CDEF-4ABC-8ABC-ABCDEFABCDEF"
    clean = sanitize_portals_row(listing(id=uppercase, bundle_id=uppercase))
    assert clean["id"] == uppercase.lower()
    assert clean["bundle_id"] == uppercase.lower()
    assert clean["collection_id"] == COLLECTION_ID


@pytest.mark.parametrize("value", ["2026-10-11T02:00:00", "not-a-time", {}, True])
def test_sanitizer_rejects_naive_or_malformed_timestamp(value):
    with pytest.raises(ValueError):
        sanitize_portals_row(listing(listed_at=value))


@pytest.mark.parametrize(
    "attributes",
    [
        None,
        {},
        [None],
        [{"type": "model", "value": {"token": PRIVATE}}],
        [{"type": "model", "value": ""}],
        [{"type": "model", "value": "x" * 257}],
        [{"type": "model", "value": "Synthetic", "rarity_per_mille": True}],
        [{"type": "model", "value": "Synthetic", "rarity_per_mille": 1.5}],
        [{"type": "model", "value": "Synthetic", "rarity_per_mille": "1.0000000001"}],
        [{"type": "model", "value": "Synthetic", "rarity_per_mille": -1}],
        [{"type": "model", "value": "Synthetic", "rarity_per_mille": 1001}],
    ],
)
def test_sanitizer_rejects_malformed_attributes(attributes):
    with pytest.raises(ValueError):
        sanitize_portals_row(listing(attributes=attributes))


@pytest.mark.parametrize("value", [Decimal("1.5"), "0.000000001", Decimal("999.999999999")])
def test_sanitizer_preserves_fractional_rarity_exactly_without_rounding(value):
    row = listing()
    row["attributes"][0]["rarity_per_mille"] = value
    clean = sanitize_portals_row(row)
    rarity = clean["attributes"][0]["rarity_per_mille"]
    assert isinstance(rarity, str)
    assert Decimal(rarity) == Decimal(value)
    assert json.loads(json.dumps(clean))["attributes"][0]["rarity_per_mille"] == rarity


@pytest.mark.parametrize("value", [0, "12.0", Decimal("1000"), None])
def test_sanitizer_keeps_integral_or_unknown_rarity(value):
    row = listing()
    row["attributes"][0]["rarity_per_mille"] = value
    clean = sanitize_portals_row(row)
    rarity = clean["attributes"][0]["rarity_per_mille"]
    if value is None:
        assert rarity is None
    else:
        assert type(rarity) is int
        assert rarity == int(Decimal(value))


@pytest.mark.parametrize("value", [Decimal("1.5"), "0.000000001", Decimal("999.999999999")])
async def test_portals_normalizes_fractional_rarity_as_unknown_canonical_permille(value):
    scope = MarketScope(
        collection_id="1234567890123456789",
        source_collection_id=COLLECTION_ID,
        name="Synthetic Gift",
        mapping_evidence="synthetic fixture mapping",
    )
    adapter = PortalsAdapter(Settings(_env_file=None, portals_collections=[scope]))
    row = listing()
    row["attributes"][0]["rarity_per_mille"] = value
    row["attributes"][1]["rarity_per_mille"] = "12.0"
    observed_at = datetime.fromisoformat("2026-10-11T02:00:00+00:00")
    try:
        for data in (row, sanitize_portals_row(row)):
            observation = adapter.normalize(data, scope, observed_at)
            assert observation.attributes[0].kind == "model"
            assert observation.attributes[0].rarity_permille is None
            assert observation.attributes[1].rarity_permille == 12
            assert observation.attributes[2].rarity_permille is None
            assert observation.price == Decimal("1.123456789")
    finally:
        await adapter.close()


def test_sanitizer_drops_unrelated_attribute_kind_without_copying_payload():
    clean = sanitize_portals_row(
        listing(
            attributes=[
                {"type": "model", "value": "Synthetic"},
                {"type": "private", "value": PRIVATE, "cookie": PRIVATE},
            ]
        )
    )
    assert clean["attributes"] == [{"type": "model", "value": "Synthetic"}]
    assert PRIVATE not in json.dumps(clean)


def test_sanitizer_rejects_duplicate_canonical_attribute_kind():
    with pytest.raises(ValueError):
        sanitize_portals_row(
            listing(
                attributes=[
                    {"type": "model", "value": "Synthetic A"},
                    {"type": "model", "value": "Synthetic B"},
                ]
            )
        )


def test_response_sanitizer_drops_unrelated_envelope_data():
    clean = sanitize_portals_response(
        {"results": [listing()], "total_count": 100, "user": PRIVATE, "session": PRIVATE}
    )
    assert set(clean) == {"results", "total_count"}
    assert clean["total_count"] == 100
    assert clean["results"][0]["id"] == SOURCE_ID
    assert PRIVATE not in json.dumps(clean)


@pytest.mark.parametrize(
    "data",
    [None, [], "json", {}, {"results": []}, {"results": None}, {"results": {}}],
)
def test_response_sanitizer_rejects_malformed_envelope(data):
    with pytest.raises(ValueError):
        sanitize_portals_response(data)


@pytest.mark.parametrize("value", [-1, True, "100", 1.5, {}, None])
def test_response_sanitizer_rejects_invalid_total_count(value):
    with pytest.raises(ValueError):
        sanitize_portals_response({"results": [], "total_count": value})


def test_response_headers_keep_timing_and_numeric_limits_without_credentials():
    clean = safe_response_headers(
        httpx.Headers(
            {
                "Date": "Sun, 11 Oct 2026 02:00:00 GMT",
                "Retry-After": "10",
                "X-RateLimit-Limit": "100",
                "X-Rate-Limit-Remaining": "0",
                "RateLimit-Reset": "1791684000",
                "Set-Cookie": PRIVATE,
                "Authorization": PRIVATE,
                "WWW-Authenticate": PRIVATE,
                "X-Request-ID": PRIVATE,
                "X-Unknown": PRIVATE,
            }
        )
    )
    assert clean == {
        "date": "2026-10-11T02:00:00+00:00",
        "retry-after": "10",
        "x-ratelimit-limit": "100",
        "x-rate-limit-remaining": "0",
        "ratelimit-reset": "1791684000",
    }
    assert PRIVATE not in json.dumps(clean)


@pytest.mark.parametrize("value", [PRIVATE, "-1", "NaN", "1e3", "9" * 129])
def test_response_headers_drop_invalid_numeric_rate_metadata(value):
    clean = safe_response_headers(httpx.Headers({"x-ratelimit-remaining": value}))
    assert clean == {}


def test_response_headers_canonicalize_retry_after_date():
    assert safe_response_headers(
        httpx.Headers({"retry-after": "Sun, 11 Oct 2026 02:00:00 GMT"})
    ) == {"retry-after": "2026-10-11T02:00:00+00:00"}


@pytest.mark.parametrize("status", [200, 403])
async def test_transport_response_metadata_never_contains_auth_or_response_body(status):
    def handler(request):
        assert request.headers["Authorization"] == PRIVATE
        return httpx.Response(
            status,
            json={"private": PRIVATE},
            headers={
                "Date": "Sun, 11 Oct 2026 02:00:00 GMT",
                "Set-Cookie": PRIVATE,
                "x-ratelimit-remaining": "10",
            },
        )

    transport = ReadOnlyHTTP(
        "https://portal-market.com",
        frozenset({("GET", "/api/nfts/search")}),
        Settings(_env_file=None, request_interval_seconds=0, max_retries=0),
        headers={"Authorization": PRIVATE},
        transport=httpx.MockTransport(handler),
    )
    try:
        if status == 403:
            with pytest.raises(MarketHTTPError, match="access_denied"):
                await transport.request("GET", "/api/nfts/search")
        else:
            assert await transport.request("GET", "/api/nfts/search") == {"private": PRIVATE}
        assert transport.last_response["status"] == status
        assert transport.last_response["path"] == "/api/nfts/search"
        assert transport.last_response["headers"]["x-ratelimit-remaining"] == "10"
        assert PRIVATE not in json.dumps(transport.last_response)
    finally:
        await transport.close()
