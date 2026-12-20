"""Offline security and schema checks for copied Tonnel listing responses."""

import copy
import io
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from app.adapters import response_import
from app.adapters.http import MarketHTTPError
from app.adapters.live_smoke import save_fixture
from app.adapters.response_import import (
    MAX_INPUT_BYTES,
    parse_imported_response,
    sanitize_tonnel_response,
    sanitize_tonnel_row,
)
from app.adapters.tonnel import TonnelAdapter
from app.config import Settings

PRIVATE = "DO_NOT_KEEP_SYNTHETIC_CREDENTIAL_OR_PROFILE"


@pytest.mark.asyncio
async def test_tonnel_read_context_and_auth_stay_on_intended_api_origin():
    def respond(request):
        assert str(request.url) == "https://gifts2.tonnel.network/api/pageGifts"
        assert request.method == "POST"
        assert request.headers["origin"] == "https://marketplace.tonnel.network"
        assert request.headers["referer"] == "https://marketplace.tonnel.network/"
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        assert json.loads(request.content)["user_auth"] == PRIVATE
        return httpx.Response(200, json=[])

    settings = Settings(_env_file=None, tonnel_auth_data=SecretStr(PRIVATE), max_retries=0)
    adapter = TonnelAdapter(settings, transport=httpx.MockTransport(respond))
    try:
        assert (
            await adapter.http.request(
                "POST",
                adapter.endpoint,
                json={"user_auth": PRIVATE},
            )
            == []
        )
    finally:
        await adapter.close()


def listing(**updates):
    row = {
        "gift_id": 9001,
        "gift_num": 42,
        "name": "Synthetic Gift",
        "asset": "TON",
        "status": "forsale",
        "price": Decimal("1.123456789"),
        "model": "Synthetic Model (1.2%)",
        "backdrop": "Synthetic Blue",
        "symbol": "Synthetic Star",
        "export_at": "2026-10-11T02:00:00Z",
        "message_post_time": 1791684000,
    }
    row.update(updates)
    return row


@pytest.mark.parametrize(
    "updates,reason",
    [
        ({"premarket": True}, "excluded_premarket"),
        ({"dutchAuctionData": {"private": PRIVATE}}, "excluded_dutchAuctionData"),
        ({"name": "Another Collection"}, "collection_mismatch"),
        ({"price": -1}, "invalid_price"),
        ({"model": {}}, "invalid_attribute"),
    ],
)
def test_rejection_codes_separate_excluded_scope_and_malformed_data(updates, reason):
    from app.config import MarketScope
    from app.domain import utcnow

    cfg = Settings(_env_file=None)
    adapter = TonnelAdapter(
        cfg, transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[]))
    )
    scope = MarketScope(
        collection_id="42",
        source_collection_id="synthetic",
        name="Synthetic Gift",
        mapping_evidence="synthetic proof",
    )
    row = listing(**updates)
    with pytest.raises(ValueError) as rejected:
        adapter.normalize(row, scope, utcnow())
    assert adapter.rejection_reason(row, scope, rejected.value) == reason
    assert PRIVATE not in reason


def test_tonnel_sanitizer_drops_credentials_profiles_and_unverified_identity():
    row = listing(
        seller={"id": 123, "username": PRIVATE},
        owner={"id": 456, "photo_url": PRIVATE},
        user={"first_name": PRIVATE},
        user_auth=PRIVATE,
        authData=PRIVATE,
        cookies={"session": PRIVATE},
        headers={"Authorization": PRIVATE},
        giftsId=PRIVATE,
        customEmojiId=PRIVATE,
        telegram_slug=PRIVATE,
        tg_id=123,
        listing_url=f"https://example.invalid/{PRIVATE}",
    )
    before = copy.deepcopy(row)

    clean = sanitize_tonnel_row(row)

    assert row == before
    assert str(clean["gift_id"]) == "9001"
    assert int(clean["gift_num"]) == 42
    assert clean["price"] == "1.123456789"
    assert clean["asset"] == "TON"
    assert clean["name"] == "Synthetic Gift"
    assert PRIVATE not in json.dumps(clean)
    assert set(clean) <= {
        "gift_id",
        "gift_num",
        "name",
        "asset",
        "status",
        "price",
        "model",
        "backdrop",
        "symbol",
        "export_at",
        "message_post_time",
        "refunded",
        "premarket",
        "telegramMarketplace",
        "buyer",
        "underLoan",
        "limited",
        "crafted",
        "auction",
        "dutchAuctionData",
        "premarketData",
        "can_transfer_since",
    }


def test_tonnel_buyer_presence_does_not_retain_private_value():
    clean = sanitize_tonnel_row(listing(buyer={"username": PRIVATE, "id": 123}))
    assert clean["buyer"] is True
    assert PRIVATE not in json.dumps(clean)
    assert sanitize_tonnel_row(listing(buyer=None))["buyer"] is False
    assert "buyer" not in sanitize_tonnel_row(listing())


@pytest.mark.parametrize("field", ["auction", "dutchAuctionData", "premarketData"])
def test_tonnel_special_scope_payloads_retain_presence_without_private_values(field):
    clean = sanitize_tonnel_row(listing(**{field: {"owner": PRIVATE}}))
    assert clean[field] is True
    assert PRIVATE not in json.dumps(clean)
    assert sanitize_tonnel_row(listing(**{field: None}))[field] is False
    assert sanitize_tonnel_row(listing(**{field: {}}))[field] is False
    assert sanitize_tonnel_row(clean) == clean
    assert field not in sanitize_tonnel_row(listing())


def test_fixture_guard_accepts_public_cookie_model_label(tmp_path, monkeypatch):
    from app.adapters import live_smoke

    monkeypatch.setattr(live_smoke, "__file__", str(tmp_path / "app/adapters/live_smoke.py"))
    clean = sanitize_tonnel_row(listing(model="Cookie Monster (2%)"))
    relative = save_fixture({"data": [clean]}, "tonnel")
    saved = json.loads((tmp_path / relative).read_text(encoding="utf-8"))
    assert saved["data"][0]["model"] == "Cookie Monster (2%)"


@pytest.mark.parametrize(
    "payload",
    [
        {"cookies": PRIVATE},
        {"nested": {"cookie_header": PRIVATE}},
        {"model": f"Cookie: {PRIVATE}"},
        {"model": f"cf_clearance={PRIVATE}"},
        {"model": f"session={PRIVATE}"},
        {"model": "tgws.synthetic_claims.synthetic_signature"},
        {"user_auth": PRIVATE},
    ],
)
def test_fixture_guard_still_rejects_sensitive_keys_and_inline_material(
    tmp_path,
    monkeypatch,
    payload,
):
    from app.adapters import live_smoke

    monkeypatch.setattr(live_smoke, "__file__", str(tmp_path / "app/adapters/live_smoke.py"))
    with pytest.raises(MarketHTTPError, match="sanitization_check_failed"):
        save_fixture({"data": [payload]}, "tonnel")
    assert not list((tmp_path / "tests/fixtures/live").glob("*.json"))


def test_real_tonnel_browser_capture_has_exact_quotes_but_no_verified_mapping_or_freshness():
    path = Path(__file__).parent / "fixtures/live/tonnel-listings-20261011T020216677880Z.json"
    capture = json.loads(path.read_text(encoding="utf-8"))
    rows = capture["data"]
    assert len(rows) == len({row["gift_id"] for row in rows}) == 10
    assert len({row["name"] for row in rows}) == 8
    assert all(row["asset"] == "TON" and row["status"] == "forsale" for row in rows)
    assert min(Decimal(row["price"]) for row in rows) == Decimal("5.5")
    assert max(Decimal(row["price"]) for row in rows) == Decimal("77")
    assert sanitize_tonnel_response(rows) == rows
    assert capture["mapping_verified"] is capture["complete"] is False
    assert capture["http_status_independently_verified"] is False
    assert capture["observed_at_basis"] == "local_import_time_not_network_event_time"
    assert all("message_post_time" not in row and "listed_at" not in row for row in rows)
    assert all(
        row["export_at"] > capture["observed_at"]
        and row["underLoan"] is row["auction"] is row["dutchAuctionData"] is False
        and row["premarketData"] is False
        for row in rows
    )
    private_or_unverified = {
        "user_auth",
        "seller",
        "owner",
        "user",
        "customEmojiId",
        "giftsId",
        "telegram_slug",
        "tg_id",
        "cookies",
        "headers",
        "message_in_channel",
    }
    assert all(private_or_unverified.isdisjoint(row) for row in rows)


@pytest.mark.parametrize("field", ["gift_id", "gift_num"])
@pytest.mark.parametrize("value", [0, -1, True, 1.5, Decimal("1.5"), None, {}, [], ""])
def test_tonnel_sanitizer_rejects_non_positive_collectible_identifiers(field, value):
    with pytest.raises(ValueError):
        sanitize_tonnel_row(listing(**{field: value}))


@pytest.mark.parametrize("field", ["gift_id", "gift_num"])
@pytest.mark.parametrize("value", ["-1", "+42", "1e3", "42.0", " 42", "0042"])
def test_tonnel_sanitizer_does_not_coerce_ambiguous_identifier_text(field, value):
    with pytest.raises(ValueError):
        sanitize_tonnel_row(listing(**{field: value}))


@pytest.mark.parametrize("field", ["gift_id", "gift_num"])
def test_tonnel_sanitizer_preserves_explicit_digit_identifiers(field):
    clean = sanitize_tonnel_row(listing(**{field: "42"}))
    assert str(clean[field]) == "42"


def test_tonnel_sanitizer_rejects_collectible_serial_outside_database_precision():
    with pytest.raises(ValueError):
        sanitize_tonnel_row(listing(gift_num=2**31))


@pytest.mark.parametrize("field", ["gift_id", "gift_num", "name", "asset", "status", "price"])
def test_tonnel_sanitizer_requires_real_listing_identity_and_quote(field):
    row = listing()
    del row[field]
    with pytest.raises(ValueError):
        sanitize_tonnel_row(row)


@pytest.mark.parametrize("value", ["sold", "listed", "", None, True, {}])
def test_tonnel_sanitizer_rejects_non_forsale_status(value):
    with pytest.raises(ValueError):
        sanitize_tonnel_row(listing(status=value))


@pytest.mark.parametrize("value", ["XTR", "USD", "ton", "", None, True, {}])
def test_tonnel_sanitizer_does_not_invent_currency_or_fx(value):
    with pytest.raises(ValueError):
        sanitize_tonnel_row(listing(asset=value))


@pytest.mark.parametrize(
    "value",
    [True, 1.234, "NaN", "Infinity", "-0.01", "1.0000000001", "1e29", {}, None],
)
def test_tonnel_sanitizer_rejects_inexact_or_invalid_prices(value):
    with pytest.raises(ValueError):
        sanitize_tonnel_row(listing(price=value))


@pytest.mark.parametrize("value", ["0", 1, Decimal("0.000000001"), "1.123456789"])
def test_tonnel_sanitizer_serializes_exact_decimal_quotes_as_strings(value):
    clean = sanitize_tonnel_row(listing(price=value))
    assert isinstance(clean["price"], str)
    assert Decimal(clean["price"]) == Decimal(value)
    json.dumps(clean)


@pytest.mark.parametrize("field", ["name", "model", "backdrop", "symbol"])
@pytest.mark.parametrize("value", [{"user_auth": PRIVATE}, [], True, "", "x" * 257, "bad\nlabel"])
def test_tonnel_sanitizer_rejects_malformed_or_control_character_labels(field, value):
    with pytest.raises(ValueError):
        sanitize_tonnel_row(listing(**{field: value}))


@pytest.mark.parametrize("field", ["model", "backdrop", "symbol"])
def test_tonnel_sanitizer_keeps_optional_attribute_presence_without_inventing_labels(field):
    row = listing(**{field: None})
    assert sanitize_tonnel_row(row)[field] is None
    del row[field]
    assert field not in sanitize_tonnel_row(row)


@pytest.mark.parametrize(
    "field",
    [
        "refunded",
        "premarket",
        "telegramMarketplace",
        "underLoan",
        "limited",
        "crafted",
    ],
)
def test_tonnel_sanitizer_retains_scope_flags_as_strict_booleans(field):
    for value in (False, True):
        assert sanitize_tonnel_row(listing(**{field: value}))[field] is value
    assert field not in sanitize_tonnel_row(listing())


@pytest.mark.parametrize(
    "field",
    [
        "refunded",
        "premarket",
        "telegramMarketplace",
        "underLoan",
        "limited",
        "crafted",
    ],
)
@pytest.mark.parametrize("value", [0, 1, "false", "true", None, {}, []])
def test_tonnel_sanitizer_rejects_ambiguous_scope_flags(field, value):
    with pytest.raises(ValueError):
        sanitize_tonnel_row(listing(**{field: value}))


@pytest.mark.parametrize("value", [{"id": "bundle"}, [9001], "bundle", True])
def test_tonnel_sanitizer_rejects_bundle_identity(value):
    with pytest.raises(ValueError):
        sanitize_tonnel_row(listing(bundleData=value))


@pytest.mark.parametrize("value", [None, {}, [], False])
def test_tonnel_sanitizer_omits_empty_bundle_payload(value):
    assert "bundleData" not in sanitize_tonnel_row(listing(bundleData=value))


@pytest.mark.parametrize("field", ["export_at", "message_post_time", "can_transfer_since"])
def test_tonnel_sanitizer_preserves_source_timestamps_without_guessing_epoch_unit(field):
    for value in (1791684000, 1791684000000):
        assert sanitize_tonnel_row(listing(**{field: value}))[field] == value
    clean = sanitize_tonnel_row(listing(**{field: "2026-10-11T05:00:00+03:00"}))
    assert clean[field] in ("2026-10-11T05:00:00+03:00", "2026-10-11T02:00:00+00:00")


@pytest.mark.parametrize("field", ["export_at", "message_post_time", "can_transfer_since"])
@pytest.mark.parametrize("value", [True, -1, 0, 1.5, {}, [], "not-a-time", "2026-10-11T02:00:00"])
def test_tonnel_sanitizer_rejects_malformed_or_naive_source_timestamps(field, value):
    with pytest.raises(ValueError):
        sanitize_tonnel_row(listing(**{field: value}))


@pytest.mark.parametrize("field", ["export_at", "message_post_time", "can_transfer_since"])
def test_tonnel_sanitizer_does_not_invent_absent_source_timestamps(field):
    row = listing()
    row.pop(field, None)
    assert field not in sanitize_tonnel_row(row)


def test_tonnel_response_sanitizer_requires_raw_list_and_sanitizes_each_row():
    clean = sanitize_tonnel_response([listing(user_auth=PRIVATE), listing(gift_id=9002)])
    assert len(clean) == 2
    assert str(clean[1]["gift_id"]) == "9002"
    assert PRIVATE not in json.dumps(clean)
    assert sanitize_tonnel_response([]) == []


@pytest.mark.parametrize(
    "value",
    [None, {}, "[]", {"results": []}, [None], [{"user_auth": PRIVATE}]],
)
def test_tonnel_response_sanitizer_rejects_unverified_envelope_or_partial_row(value):
    with pytest.raises(ValueError):
        sanitize_tonnel_response(value)


def test_tonnel_import_parser_keeps_json_decimal_precision():
    raw = '[{"gift_id":9001,"gift_num":42,"name":"Synthetic Gift",'
    raw += '"asset":"TON","status":"forsale","price":1.123456789}]'
    parsed = parse_imported_response(raw)
    assert parsed[0]["price"] == Decimal("1.123456789")
    assert isinstance(parsed[0]["price"], Decimal)
    clean = sanitize_tonnel_response(parsed)
    assert clean[0]["price"] == "1.123456789"
    assert Decimal(clean[0]["price"]) == Decimal("1.123456789")


@pytest.mark.parametrize("raw", ["not json", "[NaN]", "[Infinity]", "[-Infinity]", "[\x00]"])
def test_tonnel_import_parser_rejects_malformed_json_and_nonfinite_numbers(raw):
    with pytest.raises(ValueError):
        parse_imported_response(raw)


def test_tonnel_import_parser_rejects_oversized_input_before_parsing():
    with pytest.raises(ValueError):
        parse_imported_response(" " * (MAX_INPUT_BYTES + 1))


def test_tonnel_import_parser_measures_bytes_instead_of_unicode_characters():
    raw = '"' + "я" * (MAX_INPUT_BYTES // 2) + '"'
    assert len(raw) < MAX_INPUT_BYTES
    with pytest.raises(ValueError):
        parse_imported_response(raw)


@pytest.mark.parametrize(
    "raw",
    [
        '{"price":1,"price":2}',
        '[{"gift_id":9001,"private":{"user_auth":"a","user_auth":"b"}}]',
    ],
)
def test_tonnel_import_parser_rejects_duplicate_fields_at_any_depth(raw):
    with pytest.raises(ValueError):
        parse_imported_response(raw)


def run_import_main(monkeypatch, raw, *arguments):
    monkeypatch.setattr(
        response_import.sys,
        "argv",
        ["response_import", "--source", "tonnel", *arguments],
    )
    stdin = io.TextIOWrapper(io.BytesIO(raw if isinstance(raw, bytes) else raw.encode("utf-8")))
    monkeypatch.setattr(response_import.sys, "stdin", stdin)
    return response_import.main()


def test_tonnel_import_cli_persists_only_sanitized_rows_with_honest_provenance(
    monkeypatch,
    capsys,
):
    saved = []

    def save_fixture(fixture, source):
        assert source == "tonnel"
        saved.append(copy.deepcopy(fixture))
        return "tests/fixtures/live/tonnel-synthetic.json"

    monkeypatch.setattr(response_import, "save_fixture", save_fixture)
    raw = json.dumps([listing(price="1.123456789", user_auth=PRIVATE, buyer=PRIVATE)])

    assert run_import_main(monkeypatch, raw) == 0
    captured = capsys.readouterr()
    assert PRIVATE not in captured.out + captured.err
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["result"] == "sanitized_response_saved"
    assert report["rows"] == 1
    assert report["collector_live"] == "BLOCKED"
    (fixture,) = saved
    assert fixture["source"] == "tonnel"
    assert fixture["origin"] == "https://gifts2.tonnel.network"
    assert fixture["endpoint"] == "/api/pageGifts"
    assert fixture["mapping_verified"] is False
    assert fixture["complete"] is False
    assert fixture["http_status_independently_verified"] is False
    assert fixture["capture_kind"] == "operator_copied_browser_response"
    assert fixture["observed_at_basis"] == "local_import_time_not_network_event_time"
    assert fixture["source_timestamp_units"] == "unverified_for_numeric_fields"
    assert fixture["data"][0]["buyer"] is True
    assert PRIVATE not in json.dumps(fixture)


@pytest.mark.parametrize("mode", ["bad_json", "bad_schema", "non_utf8", "oversized", "write"])
def test_tonnel_import_cli_never_prints_invalid_response_or_exception_material(
    monkeypatch,
    capsys,
    mode,
):
    saved = []

    def save_fixture(fixture, source):
        saved.append(fixture)
        raise OSError(PRIVATE)

    monkeypatch.setattr(response_import, "save_fixture", save_fixture)
    valid_raw = json.dumps([listing(price="1.123456789", user_auth=PRIVATE)])
    raw = {
        "bad_json": PRIVATE,
        "bad_schema": json.dumps({"user_auth": PRIVATE}),
        "non_utf8": b"\xff" + PRIVATE.encode(),
        "oversized": " " * (MAX_INPUT_BYTES + 1) + PRIVATE,
        "write": valid_raw,
    }[mode]

    assert run_import_main(monkeypatch, raw) == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    assert PRIVATE not in captured.out
    assert json.loads(captured.out) == {
        "source": "tonnel",
        "result": "response_not_saved",
        "code": "invalid_response_or_local_write",
    }
    assert len(saved) == (1 if mode == "write" else 0)


def test_tonnel_import_describe_only_reports_types_without_writing_raw_or_private_values(
    monkeypatch,
    capsys,
):
    def save_fixture(fixture, source):
        pytest.fail("Schema-only inspection attempted fixture persistence")

    monkeypatch.setattr(response_import, "save_fixture", save_fixture)
    raw = json.dumps(
        [
            {
                "gift_id": 9001,
                "price": "1.123456789",
                "user_auth": PRIVATE,
                "seller": {"username": PRIVATE},
                "unsafe\nfield": PRIVATE,
            }
        ]
    )
    assert run_import_main(monkeypatch, raw, "--describe-only") == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    assert PRIVATE not in captured.out
    assert "unsafe" not in captured.out
    report = json.loads(captured.out)
    assert report["result"] == "schema_description"
    assert report["row_count"] == 1
    assert report["row_field_types"] == {
        "gift_id": "int",
        "price": "str",
        "user_auth": "str",
        "seller": "dict",
    }


@pytest.mark.asyncio
async def test_tonnel_http_200_invalid_auth_is_not_schema_change():
    from app.config import MarketScope

    adapter = TonnelAdapter(
        Settings(_env_file=None, tonnel_enabled=True, max_retries=0),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"status": "error", "message": "invalid auth data"})
        ),
    )
    adapter.scopes = {
        "42": MarketScope(
            collection_id="42",
            source_collection_id="synthetic",
            name="Synthetic Gift",
            mapping_evidence="synthetic proof",
        )
    }
    try:
        with pytest.raises(MarketHTTPError) as error:
            await adapter.get_listings("42")
        assert error.value.code == "authentication_failed"
    finally:
        await adapter.close()
