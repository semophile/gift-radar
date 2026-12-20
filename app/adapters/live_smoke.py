"""Bounded read-only Portals probe; persist only validated public listing fields."""

import argparse
import asyncio
import json
import logging
import re
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from app.adapters.http import MarketHTTPError
from app.adapters.marketplace import amount, integral_rarity, label_attribute, number, timestamp
from app.adapters.portals import PortalsAdapter
from app.config import Settings


def _uuid(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("invalid_source_id")
    try:
        return str(UUID(value))
    except ValueError:
        raise ValueError("invalid_source_id") from None


def sanitize_portals_row(row: Any) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise ValueError("invalid_listing")
    serial = row.get("external_collection_number")
    if isinstance(serial, bool) or not isinstance(serial, int) or serial <= 0:
        raise ValueError("invalid_serial")
    serial = number(serial)
    if row.get("status") != "listed":
        raise ValueError("invalid_status")
    result: dict[str, Any] = {
        "id": _uuid(row.get("id")),
        "collection_id": _uuid(row.get("collection_id")),
        "external_collection_number": serial,
        "status": "listed",
        "price": str(amount(row.get("price"))),
    }
    for key in ("currency", "asset"):
        if key in row:
            if row[key] != "TON":
                raise ValueError("unsupported_currency")
            result[key] = "TON"
    if "bundle_id" in row:
        result["bundle_id"] = None if row["bundle_id"] is None else _uuid(row["bundle_id"])
    if "premarket" in row:
        if row["premarket"] is not False:
            raise ValueError("unsupported_premarket")
        result["premarket"] = False
    if "premarket_status" in row:
        if row["premarket_status"] not in (None, "without_premarket"):
            raise ValueError("unsupported_premarket")
        result["premarket_status"] = row["premarket_status"]
    for key in ("listed_at", "unlocks_at"):
        if key in row:
            if row[key] is not None and not isinstance(row[key], str):
                raise ValueError("invalid_source_timestamp")
            parsed = timestamp(row[key])
            result[key] = parsed.isoformat() if parsed else None
    attributes = row.get("attributes")
    if not isinstance(attributes, list):
        raise ValueError("invalid_attributes")
    sanitized = []
    seen = set()
    for attr in attributes:
        if not isinstance(attr, dict) or not isinstance(attr.get("type"), str):
            raise ValueError("invalid_attribute")
        kind = attr["type"].lower()
        if kind not in ("model", "backdrop", "symbol"):
            continue
        if kind in seen:
            raise ValueError("duplicate_attribute")
        seen.add(kind)
        label = attr.get("value")
        if not isinstance(label, str) or any(ord(char) < 32 or ord(char) == 127 for char in label):
            raise ValueError("invalid_attribute_label")
        raw_rarity = attr.get("rarity_per_mille")
        validated = label_attribute(kind, label, integral_rarity(raw_rarity))
        item: dict[str, Any] = {"type": kind, "value": validated.name}
        if "rarity_per_mille" in attr:
            item["rarity_per_mille"] = (
                validated.rarity_permille
                if raw_rarity is None or validated.rarity_permille is not None
                else str(amount(raw_rarity))
            )
        sanitized.append(item)
    result["attributes"] = sanitized
    return result


def sanitize_portals_response(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("invalid_response")
    total = data.get("total_count")
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        raise ValueError("invalid_total_count")
    return {"results": [sanitize_portals_row(row) for row in data["results"]], "total_count": total}


async def probe_portals(
    settings: Settings,
    source_collection_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    token = settings.portals_auth_token
    if not token or not token.get_secret_value():
        raise MarketHTTPError("credential_missing")
    settings = settings.model_copy(update={"max_retries": 0, "request_timeout_seconds": 15})
    adapter = PortalsAdapter(settings)
    anonymous = PortalsAdapter(settings.model_copy(update={"portals_auth_token": None}))
    parameters: dict[str, Any] = {
        "offset": 0,
        "limit": 10,
        "sort_by": "listed_at desc",
        "status": "listed",
        "exclude_bundled": "true",
        "premarket_status": "without_premarket",
    }
    if source_collection_id is not None:
        parameters["collection_ids"] = _uuid(source_collection_id)
    observations: list[dict[str, Any]] = []
    try:
        try:
            baseline = await anonymous.http.request(
                "GET",
                anonymous.endpoint,
                params={
                    **parameters,
                    "limit": 1,
                },
            )
            sanitize_portals_response(baseline)
            auth_baseline: dict[str, Any] = {"result": "anonymous_access_available"}
        except MarketHTTPError as error:
            auth_baseline = {"result": error.code, "http_status": error.status_code}
        except (ValueError, KeyError, TypeError, AttributeError):
            auth_baseline = {"result": "anonymous_schema_unverified"}
        for offset in (0, 10, 0):
            started = time.monotonic()
            data = await adapter.http.request(
                "GET",
                adapter.endpoint,
                params={
                    **parameters,
                    "offset": offset,
                },
            )
            cleaned = sanitize_portals_response(data)
            if source_collection_id is not None and any(
                row["collection_id"] != parameters["collection_ids"] for row in cleaned["results"]
            ):
                raise MarketHTTPError("collection_filter_mismatch")
            if len(cleaned["results"]) > parameters["limit"]:
                raise MarketHTTPError("schema_changed")
            observations.append(
                {
                    "offset": offset,
                    "limit": parameters["limit"],
                    "observed_at": datetime.now(UTC).isoformat(),
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                    "response": dict(adapter.http.last_response or {}),
                    "data": cleaned,
                }
            )
        first, second, repeat = observations
        page_ids = [
            {row["id"] for row in observation["data"]["results"]} for observation in observations
        ]
        rows = [row for observation in observations[:2] for row in observation["data"]["results"]]
        ages = []
        for row in rows:
            event = timestamp(row.get("listed_at"))
            if event:
                ages.append((datetime.fromisoformat(second["observed_at"]) - event).total_seconds())
        report = {
            "source": "portals",
            "origin": adapter.origin,
            "endpoint": adapter.endpoint,
            "source_collection_id": parameters.get("collection_ids"),
            "auth_request_accepted": True,
            "auth_validation_confirmed": False,
            "unauthenticated_baseline": auth_baseline,
            "pages_checked": 2,
            "page_counts": [len(first["data"]["results"]), len(second["data"]["results"])],
            "distinct_listing_ids": len(page_ids[0] | page_ids[1]),
            "cross_page_duplicate_ids": len(page_ids[0] & page_ids[1]),
            "repeat_first_page_common_ids": len(page_ids[0] & page_ids[2]),
            "repeat_interval_seconds": round(
                (
                    datetime.fromisoformat(repeat["observed_at"])
                    - datetime.fromisoformat(first["observed_at"])
                ).total_seconds(),
                3,
            ),
            "source_listing_timestamp_count": len(ages),
            "listing_age_seconds_min": min(ages) if ages else None,
            "listing_age_seconds_max": max(ages) if ages else None,
            "explicit_currency_count": sum("currency" in row or "asset" in row for row in rows),
            "quoted_price_min": str(min(Decimal(row["price"]) for row in rows)) if rows else None,
            "quoted_price_max": str(max(Decimal(row["price"]) for row in rows)) if rows else None,
            "mapping_verified": False,
            "complete": False,
            "freshness_basis": "local_observation_interval_and_source_listing_age",
            "source_update_latency": "unknown",
            "rate_limit_contract": "unknown",
        }
        fixture = {**report, "observations": observations}
        return report, fixture
    finally:
        await adapter.close()
        await anonymous.close()


def save_fixture(fixture: dict[str, Any], source: str = "portals") -> str:
    if source not in ("portals", "tonnel"):
        raise MarketHTTPError("unknown_source")
    project = Path(__file__).resolve().parents[2]
    directory = project / "tests" / "fixtures" / "live"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = directory / f"{source}-listings-{stamp}.json"
    serialized = json.dumps(fixture, ensure_ascii=False, indent=2) + "\n"
    if re.search(
        r"authorization|initdata|authdata|query_id|photo_url|username|user_auth|"
        r'"[^"\n]*cookie[^"\n]*"\s*:|'
        r"(?:cookie|cf_clearance|session)\s*[:=]|"
        r"tgws\.[A-Za-z0-9_-]+\.",
        serialized,
        re.IGNORECASE,
    ):
        raise MarketHTTPError("sanitization_check_failed")
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(serialized)
    return path.relative_to(project).as_posix()


async def _main() -> int:
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-collection-id")
    args = parser.parse_args()
    try:
        report, fixture = await probe_portals(Settings(), args.source_collection_id)
        path = await asyncio.to_thread(save_fixture, fixture)
        print(json.dumps({**report, "fixture": path}, ensure_ascii=True))
        return 0
    except MarketHTTPError as error:
        print(
            json.dumps(
                {
                    "source": "portals",
                    "result": "blocked",
                    "code": error.code,
                    "http_status": error.status_code,
                }
            )
        )
    except Exception:
        print('{"source":"portals","result":"blocked","code":"local_smoke_failed"}')
    return 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
