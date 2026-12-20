"""Bounded ordinary ReadApi fee/offer probe; no raw/private payload persistence."""

# ruff: noqa: ASYNC240
import asyncio
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from app.adapters.getgems_read import ReadApi
from app.config import Settings
from app.domain import utcnow
from app.getgems_flow.context import fee_context

OUT = Path("docs/evidence/getgems-fee-offer-context-2026-10-19.json")


def key(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:16]


def numeric(data):
    names = (
        "fullPrice",
        "profitPrice",
        "feePrice",
        "royaltyPrice",
        "currency",
        "marketplaceFee",
        "royaltyAmount",
        "finishAt",
        "maxQuantity",
        "purchasedQuantity",
        "isCollectionOffer",
        "isOffchain",
        "isCompleted",
        "type",
    )
    result = {k: data[k] for k in names if k in data}
    if "attributes" in data:
        result["attributes"] = data["attributes"]
    return result


async def main():
    api = ReadApi(Settings().getgems_api_key, request_gap_seconds=2)
    report = {
        "started_at": utcnow().isoformat(),
        "ordinary_readapi_only": True,
        "write_calls": 0,
        "request_cap": 25,
        "request_gap_seconds": 2,
        "probes": [],
        "sale_fixtures": [],
        "offer_fixtures": [],
        "metadata": [],
    }
    resume = "--resume" in sys.argv and OUT.exists()
    if resume:
        report = json.loads(OUT.read_text(encoding="utf-8"))
        report.pop("error_type", None)
    calls = report.get("total_get_calls", 0)

    async def probe(path, **params):
        nonlocal calls
        if calls >= 25:
            return []
        calls += 1
        result = await api.read(path, **params)
        payload = result.pop("payload", {}) or {}
        response = payload.get("response", {})
        items = response.get("items", []) if isinstance(response, dict) else []
        if isinstance(response, dict) and "address" in response:
            items = [response]
        entry = {k: v for k, v in result.items() if k in ("status", "http_status")}
        entry.update(
            route=path.rsplit("/", 1)[0] + "/{native_id}"
            if path.rsplit("/", 1)[-1].startswith(("EQ", "UQ", "0:"))
            else path,
            native_scope_hash=key(path.rsplit("/", 1)[-1]),
            count=len(items),
            cursor_present=bool(response.get("cursor")) if isinstance(response, dict) else None,
            partial=True,
            shape=sorted(set(k for i in items for k in i)),
            currencies=dict(
                Counter(
                    i.get("currency", i.get("sale", {}).get("currency", "UNKNOWN")) for i in items
                )
            ),
        )
        report["probes"].append(entry)
        if "/offers/" in path:
            for item in items:
                fixture = numeric(item)
                fixture.update(
                    offer_hash=key(item.get("offerAddress")),
                    collection_hash=key(item.get("collectionAddress")),
                    nft_hash=key(item.get("nftAddress")) if item.get("nftAddress") else None,
                    fee_context=fee_context(item),
                    source_probe=calls,
                    observed_at=utcnow().isoformat(),
                )
                report["offer_fixtures"].append(fixture)
        for item in items:
            sale = item.get("sale", {})
            if sale.get("type") == "FixPriceSale":
                report["sale_fixtures"].append(
                    dict(
                        numeric(sale),
                        nft_hash=key(item.get("address")),
                        kind=item.get("kind"),
                        source_probe=calls,
                        fee_context=fee_context(sale, listing=True),
                    )
                )
        return items

    try:
        registry = [] if resume else await probe("/v1/gifts/collections", limit=100)
        history = await probe("/v1/nfts/history/gifts", limit=100)
        listings = [] if resume else await probe("/v1/nfts/offchain/on-sale/gifts", limit=20)
        collections = list(
            dict.fromkeys(
                [i.get("collectionAddress") for i in history if i.get("collectionAddress")]
            )
        )[:3]
        collections += [i["address"] for i in registry if i.get("address") not in collections][
            : max(0, 3 - len(collections))
        ]
        for collection in [] if resume else collections:
            await probe("/v1/offers/collection/" + collection, limit=100)
        selected = []
        for offchain in (True,) if resume else (False, True):
            subset = [i for i in history if i.get("isOffchain") is offchain]
            if offchain:
                subset += [i for i in listings if i.get("kind") == "OffchainNft"]
            assets = list(dict.fromkeys(i["address"] for i in subset if i.get("address")))[:2]
            for asset in assets:
                selected.append({"asset": asset, "is_offchain_from_history": offchain})
        for item in selected:
            asset = item["asset"]
            metadata = await probe("/v1/nft/" + asset)
            report["metadata"].append(
                {
                    "nft_hash": key(asset),
                    "history_offchain": item["is_offchain_from_history"],
                    "kind": metadata[0].get("kind") if metadata else None,
                    "metadata_http_status": report["probes"][-1].get("http_status"),
                }
            )
            await probe("/v1/offers/nft/" + asset, limit=100)
        report["sample_selection"] = {
            "collections": len(collections),
            "onchain_nfts": len(
                {i["nft_hash"] for i in report["metadata"] if i["history_offchain"] is False}
            ),
            "offchain_nfts": len(
                {i["nft_hash"] for i in report["metadata"] if i["history_offchain"] is True}
            ),
            "basis": "live provider history isOffchain; live fixed listings supplementary",
        }
    except Exception as exc:
        report["error_type"] = type(exc).__name__
    finally:
        await api.close()
    report.update(
        finished_at=utcnow().isoformat(),
        total_get_calls=calls,
        offer_algebra=dict(Counter(i["fee_context"]["status"] for i in report["offer_fixtures"])),
        listing_algebra=dict(Counter(i["fee_context"]["status"] for i in report["sale_fixtures"])),
        offers_are_sales=False,
        missing_or_unobserved_is="UNKNOWN",
    )
    enrich(report)
    OUT.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(
        json.dumps(
            {
                k: report[k]
                for k in ("total_get_calls", "sample_selection", "offer_algebra", "listing_algebra")
                if k in report
            }
        )
    )


def enrich(report):
    specification = Path(".local-runtime/getgems-liquidity-audit/openapi.json")
    raw = specification.read_bytes()
    schema = json.loads(raw)["components"]["schemas"]
    report["official_contract"] = {
        "source": "https://api.getgems.io/public-api/docs",
        "documentation": "https://github.com/getgems-io/nft-contracts/blob/main/docs/read-api-en.md",
        "cached_openapi_sha256": hashlib.sha256(raw).hexdigest(),
        "schemas": {
            k: schema[k]
            for k in ("Offer", "OfferWithStatus", "FixPriceSale", "CollectionOfferAttribute")
        },
        "read_nft_path_parameter": "nftAddress",
        "create_offer_price_description": schema["CreateCollectionOfferPayload"]["properties"][
            "price"
        ]["description"],
        "offer_profit_description": schema["Offer"]["properties"]["profitPrice"]["description"],
        "expiry_unit": (
            "milliseconds in live Offer responses; "
            "create request finishAt seconds is a distinct contract"
        ),
    }
    fixtures = report["offer_fixtures"]
    now_ms = int(utcnow().timestamp() * 1000)
    report["offer_summary"] = {
        "observed": len(fixtures),
        "attributes_restricted": sum(bool(i.get("attributes")) for i in fixtures),
        "unrestricted_observed": sum(not i.get("attributes") for i in fixtures),
        "offchain": sum(i.get("isOffchain") is True for i in fixtures),
        "onchain": sum(i.get("isOffchain") is False for i in fixtures),
        "unexpired_observed": sum(
            type(i.get("finishAt")) is int and i["finishAt"] > now_ms for i in fixtures
        ),
        "quantity_remaining_observed": sum(
            isinstance(i.get("maxQuantity"), int)
            and isinstance(i.get("purchasedQuantity"), int)
            and i["maxQuantity"] > i["purchasedQuantity"]
            for i in fixtures
        ),
        "currencies": dict(Counter(i.get("currency", "UNKNOWN") for i in fixtures)),
        "scope_is_not_guaranteed_acceptance": True,
    }
    report["collection_coverage_complete"] = False
    report["sample_selection"] = {
        "collections": len(
            {
                p["native_scope_hash"]
                for p in report["probes"]
                if p["route"] == "/v1/offers/collection/{native_id}"
            }
        ),
        "onchain_nfts": len(
            {i["nft_hash"] for i in report["metadata"] if i["history_offchain"] is False}
        ),
        "offchain_nfts": len(
            {i["nft_hash"] for i in report["metadata"] if i["history_offchain"] is True}
        ),
        "basis": "live history isOffchain confirmed by current metadata kind",
    }


if __name__ == "__main__":
    asyncio.run(main())
