"""Verify public marketplace identity against authenticated Telegram reads."""

import asyncio
import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.adapters.live_smoke import sanitize_portals_row, save_fixture
from app.adapters.marketplace import identifier, number
from app.adapters.portals import PortalsAdapter
from app.adapters.response_import import sanitize_tonnel_row
from app.adapters.telegram import TelegramAdapter
from app.config import MarketScope, Settings

SLUG = re.compile(r"[A-Za-z][A-Za-z0-9]{0,63}-[1-9][0-9]{0,9}")
TONNEL_FIXTURE = "tests/fixtures/live/tonnel-listings-20261011T020216677880Z.json"


def public_telegram_identity(gift: Any) -> dict[str, Any]:
    from pyrogram.raw import types

    if not isinstance(gift, types.StarGiftUnique) or not SLUG.fullmatch(gift.slug):
        raise ValueError("unsupported_telegram_identity")
    attributes = {}
    for attr in gift.attributes:
        if isinstance(attr, types.StarGiftAttributeModel):
            kind, source_id = "model", str(attr.document.id)
        elif isinstance(attr, types.StarGiftAttributePattern):
            kind, source_id = "symbol", str(attr.document.id)
        elif isinstance(attr, types.StarGiftAttributeBackdrop):
            kind, source_id = "backdrop", str(attr.backdrop_id)
        else:
            continue
        if kind in attributes or not isinstance(attr.name, str) or not 0 < len(attr.name) <= 256:
            raise ValueError("invalid_telegram_attributes")
        attributes[kind] = {"name": attr.name, "source_id": source_id}
    if set(attributes) != {"model", "backdrop", "symbol"}:
        raise ValueError("incomplete_telegram_attributes")
    unique_id, base_id = identifier(gift.id), identifier(gift.gift_id)
    if not all(re.fullmatch(r"[1-9][0-9]*", value) for value in (unique_id, base_id)):
        raise ValueError("invalid_telegram_ids")
    serial = number(gift.num)
    if not isinstance(gift.title, str) or not 0 < len(gift.title) <= 256:
        raise ValueError("invalid_telegram_title")
    if int(gift.slug.rsplit("-", 1)[1]) != serial:
        raise ValueError("telegram_slug_serial_mismatch")
    return {
        "unique_gift_id": unique_id,
        "base_gift_id": base_id,
        "slug": gift.slug,
        "number": serial,
        "title": gift.title,
        "attributes": attributes,
    }


def verify_portals(row: dict[str, Any], gift: Any) -> dict[str, Any]:
    clean = sanitize_portals_row(row)
    telegram = public_telegram_identity(gift)
    provider_slug = row.get("tg_id")
    labels = {attr["type"]: attr["value"] for attr in clean["attributes"]}
    if (
        not isinstance(provider_slug, str)
        or not SLUG.fullmatch(provider_slug)
        or provider_slug != telegram["slug"]
        or clean["external_collection_number"] != telegram["number"]
        or row.get("name") != telegram["title"]
        or labels != {key: value["name"] for key, value in telegram["attributes"].items()}
    ):
        raise ValueError("provider_telegram_identity_conflict")
    return {
        "source": "portals",
        "source_collection_id": clean["collection_id"],
        "source_gift_id": clean["id"],
        "provider_slug_field": "tg_id",
        "provider_slug": provider_slug,
        "telegram": telegram,
        "matched": ["explicit_slug", "serial", "title", "model", "backdrop", "symbol"],
    }


def tonnel_query_slug(row: dict[str, Any], anchor: dict[str, Any]) -> str:
    # Prefix comes from an authenticated, already matched Telegram gift, never a display name.
    clean = sanitize_tonnel_row(row)
    telegram = anchor["telegram"]
    if clean["name"] != telegram["title"] or not SLUG.fullmatch(telegram["slug"]):
        raise ValueError("unverified_collection_anchor")
    return f"{telegram['slug'].rsplit('-', 1)[0]}-{clean['gift_num']}"


def verify_tonnel(row: dict[str, Any], gift: Any, anchor: dict[str, Any]) -> dict[str, Any]:
    clean = sanitize_tonnel_row(row)
    telegram = public_telegram_identity(gift)
    labels = {
        kind: re.sub(r" \([0-9]+(?:\.[0-9]+)?%\)$", "", clean[kind])
        for kind in ("model", "backdrop", "symbol")
        if isinstance(clean.get(kind), str)
    }
    if (
        telegram["slug"] != tonnel_query_slug(clean, anchor)
        or telegram["base_gift_id"] != anchor["telegram"]["base_gift_id"]
        or telegram["number"] != clean["gift_num"]
        or telegram["title"] != clean["name"]
        or labels != {key: value["name"] for key, value in telegram["attributes"].items()}
    ):
        raise ValueError("provider_telegram_identity_conflict")
    return {
        "source": "tonnel",
        "source_collection_id": f"telegram-base:{telegram['base_gift_id']}",
        "source_collection_id_basis": "configured_query_route_not_provider_native_id",
        "source_gift_id": clean["gift_id"],
        "telegram": telegram,
        "capture_kind": "operator_copied_browser_response",
        "matched": [
            "official_prefix_anchor",
            "serial",
            "base_gift_id",
            "title",
            "model",
            "backdrop",
            "symbol",
        ],
    }


def save_proof(project: Path, relative: str, proof: dict[str, Any]) -> None:
    path = project / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(proof, ensure_ascii=True, indent=2) + "\n")


async def run() -> dict[str, Any]:
    project = (await asyncio.to_thread(Path(__file__).resolve)).parents[2]
    settings = Settings().model_copy(update={"telegram_enabled": True, "max_retries": 0})
    portals, telegram = PortalsAdapter(settings), TelegramAdapter(settings)
    checks, captures = [], []
    try:
        for label, params in (
            ("Fresh Socks", {"collection_ids": "5dcccebc-1977-47db-8e3e-6f92bb83c15d"}),
            ("Lucky Locket", {"search": "Lucky Locket"}),
        ):
            data = await portals.http.request(
                "GET",
                portals.endpoint,
                params={
                    "offset": 0,
                    "limit": 3,
                    "status": "listed",
                    "exclude_bundled": "true",
                    "premarket_status": "without_premarket",
                    **params,
                },
            )
            row = next(r for r in data["results"] if r.get("name") == label)
            slug = row.get("tg_id")
            if not isinstance(slug, str) or not SLUG.fullmatch(slug):
                raise ValueError("provider_explicit_slug_missing")
            result = await telegram.get_gift(slug)
            check = verify_portals(row, result.gift)
            checks.append(check)
            metadata = portals.http.last_response
            if metadata is None:
                raise ValueError("missing_http_observation")
            captures.append(
                {
                    "source": "portals",
                    "origin": portals.origin,
                    "endpoint": portals.endpoint,
                    "capture_kind": "direct_read_only_http",
                    "complete": False,
                    "observed_at": metadata["received_at"],
                    "metadata": metadata,
                    "data": {
                        "results": [sanitize_portals_row(r) for r in data["results"]],
                        "total_count": data["total_count"],
                    },
                }
            )
        anchor = next(check for check in checks if check["telegram"]["title"] == "Lucky Locket")
        capture = json.loads(
            await asyncio.to_thread(
                (project / TONNEL_FIXTURE).read_text,
                encoding="utf-8",
            )
        )
        for row in capture["data"]:
            if row["name"] == anchor["telegram"]["title"]:
                result = await telegram.get_gift(tonnel_query_slug(row, anchor))
                check = verify_tonnel(row, result.gift, anchor)
                check["provider_fixture"] = TONNEL_FIXTURE
                check["provider_observed_at"] = capture["observed_at"]
                check["provider_observed_at_basis"] = capture["observed_at_basis"]
                checks.append(check)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        relative = f"docs/evidence/phase2-mappings-{stamp}.json"
        proof = {
            "verified_at": datetime.now(UTC).isoformat(),
            "telegram_endpoint": "payments.getUniqueStarGift",
            "telegram_auth": "authenticated_existing_session",
            "checks": checks,
            "portals_captures": [
                await asyncio.to_thread(save_fixture, captured) for captured in captures
            ],
        }
        await asyncio.to_thread(save_proof, project, relative, proof)
        scopes: dict[str, dict[str, MarketScope]] = {"portals": {}, "tonnel": {}}
        for check in checks:
            identity = check["telegram"]
            scopes[check["source"]][identity["base_gift_id"]] = MarketScope(
                collection_id=identity["base_gift_id"],
                source_collection_id=check["source_collection_id"],
                name=identity["title"],
                mapping_evidence=relative,
            )
        return {
            "result": "verified",
            "evidence": relative,
            "checks": len(checks),
            "scopes": {
                source: [scope.model_dump() for scope in values.values()]
                for source, values in scopes.items()
            },
        }
    finally:
        await portals.close()
        await telegram.close()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        print(json.dumps(asyncio.run(run()), ensure_ascii=True))
    except Exception:
        print('{"result":"BLOCKED","code":"mapping_read_or_verification_failed"}')
        raise SystemExit(2) from None
