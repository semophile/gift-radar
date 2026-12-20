"""Sanitize one manually copied public Tonnel response; never send HTTP requests."""

import argparse
import json
import logging
import re
import sys
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.adapters.live_smoke import save_fixture
from app.adapters.marketplace import amount, identifier, number, timestamp
from app.adapters.tonnel import TonnelAdapter

MAX_INPUT_BYTES = 2_000_000


def _label(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 256
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError("invalid_public_label")
    return value


def sanitize_tonnel_row(row: Any) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise ValueError("invalid_listing")
    native_id = identifier(row.get("gift_id"))
    if not re.fullmatch(r"[1-9][0-9]*", native_id):
        raise ValueError("invalid_source_id")
    if row.get("asset") != "TON" or row.get("status") != "forsale":
        raise ValueError("unsupported_quote")
    result: dict[str, Any] = {
        "gift_id": native_id,
        "gift_num": number(row.get("gift_num")),
        "name": _label(row.get("name")),
        "asset": "TON",
        "status": "forsale",
        "price": str(amount(row.get("price"))),
    }
    for key in ("model", "backdrop", "symbol"):
        if key in row:
            result[key] = _label(row[key]) if row[key] is not None else None
    for key in ("refunded", "premarket", "telegramMarketplace", "underLoan", "limited", "crafted"):
        if key in row:
            if not isinstance(row[key], bool):
                raise ValueError("invalid_scope_flag")
            result[key] = row[key]
    if row.get("bundleData"):
        raise ValueError("unsupported_bundle")
    if "buyer" in row:
        # Preserve availability semantics while removing every buyer identity value.
        result["buyer"] = bool(row["buyer"])
    for key in ("auction", "dutchAuctionData", "premarketData"):
        if key in row:
            # Do not discard scope exclusions or retain private nested payloads.
            result[key] = bool(row[key])
    for key in ("export_at", "message_post_time", "can_transfer_since"):
        if key in row:
            value = row[key]
            if value is None:
                result[key] = None
            elif isinstance(value, int) and not isinstance(value, bool) and 0 < value < 10**15:
                # Units and event meaning are deliberately not guessed.
                result[key] = value
            elif isinstance(value, str) and re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ]", value):
                parsed = timestamp(value)
                if parsed is None:
                    raise ValueError("invalid_source_timestamp")
                result[key] = parsed.isoformat()
            else:
                raise ValueError("invalid_source_timestamp")
    return result


def sanitize_tonnel_response(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list) or len(data) > 100:
        raise ValueError("invalid_response")
    return [sanitize_tonnel_row(row) for row in data]


def _reject_constant(value: str) -> None:
    raise ValueError("non_finite_number")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_field")
        result[key] = value
    return result


def parse_imported_response(raw: str) -> Any:
    if len(raw.encode("utf-8")) > MAX_INPUT_BYTES or "\x00" in raw:
        raise ValueError("invalid_input_size")
    try:
        return json.loads(
            raw,
            parse_float=Decimal,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_object,
        )
    except (ValueError, RecursionError):
        raise ValueError("invalid_response_json") from None


def _describe(data: Any) -> dict[str, Any]:
    row = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    return {
        "root_type": type(data).__name__,
        "row_count": len(data) if isinstance(data, list) else None,
        "row_field_types": {
            key: type(value).__name__
            for key, value in row.items()
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key)
        },
    }


def main() -> int:
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("tonnel",), required=True)
    parser.add_argument("--describe-only", action="store_true")
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("invalid_input_size")
        data = parse_imported_response(raw.decode("utf-8"))
        if args.describe_only:
            print(
                json.dumps(
                    {
                        "source": "tonnel",
                        "result": "schema_description",
                        **_describe(data),
                    }
                )
            )
            return 2  # Keep the clipboard until successful sanitization.
        rows = sanitize_tonnel_response(data)
        now = datetime.now(UTC).isoformat()
        fixture = {
            "source": "tonnel",
            "origin": TonnelAdapter.origin,
            "endpoint": TonnelAdapter.endpoint,
            "capture_kind": "operator_copied_browser_response",
            "operator_reported_http_status": 200,
            "http_status_independently_verified": False,
            "observed_at": now,
            "observed_at_basis": "local_import_time_not_network_event_time",
            "mapping_verified": False,
            "complete": False,
            "source_timestamp_units": "unverified_for_numeric_fields",
            "privacy_transforms": {
                key: "boolean_presence_only"
                for key in ("buyer", "auction", "dutchAuctionData", "premarketData")
            },
            "data": rows,
        }
        path = save_fixture(fixture, "tonnel")
        print(
            json.dumps(
                {
                    "source": "tonnel",
                    "result": "sanitized_response_saved",
                    "rows": len(rows),
                    "fixture": path,
                    "collector_live": "BLOCKED",
                }
            )
        )
        return 0
    except Exception:
        print(
            '{"source":"tonnel","result":"response_not_saved","code":"invalid_response_or_local_write"}'
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
