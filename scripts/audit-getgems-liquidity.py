"""Bounded read-only Phase Zero audit. Never persist private provider payloads."""
# ruff: noqa: ASYNC240

import asyncio
import json
from collections import Counter
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import quantiles

from sqlalchemy import select, text

from app.adapters import getgems_read
from app.adapters.getgems import safe_item
from app.config import Settings
from app.db import status_database
from app.domain import utcnow
from app.getgems import history_fact
from app.models import CollectionAlias, MarketplaceEvidence

OUTPUT = Path(".local-runtime/getgems-liquidity-audit")


async def supplement():
    """Recompute bounded causal DB diagnostics against the original live cutoff."""
    from datetime import datetime

    report = json.loads((OUTPUT / "audit.json").read_text(encoding="utf-8"))
    cutoff = datetime.fromisoformat(report["cutoff"])
    cfg = Settings()
    engine, sessions = status_database(cfg)
    extra = {"cutoff": cutoff.isoformat(), "statement_timeout_ms": 8000}
    try:
        async with sessions() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text("SET LOCAL statement_timeout='8000ms'"))
            scopes = set(
                await session.scalars(
                    select(CollectionAlias.source_collection_id).where(
                        CollectionAlias.source == "getgems"
                    )
                )
            )
            extra["scopes"] = {
                "env": len(cfg.getgems_collections),
                "verified_db": len(scopes),
                "note": "runtime expands environment via verified_settings",
            }
            extra["all_rows_by_kind"] = "UNKNOWN: full aggregate exceeded 8s budget"
            rows = (
                await session.scalars(
                    select(MarketplaceEvidence)
                    .where(
                        MarketplaceEvidence.source == "getgems",
                        MarketplaceEvidence.kind == "history_sold",
                        MarketplaceEvidence.observed_at >= cutoff - timedelta(days=7),
                        MarketplaceEvidence.observed_at <= cutoff,
                        MarketplaceEvidence.ingested_at <= cutoff,
                    )
                    .order_by(MarketplaceEvidence.observed_at.desc())
                    .limit(50001)
                )
            ).all()
            extra["sold_rows_capped"] = len(rows) > 50000
            rows = rows[:50000]
            versions = Counter(r.payload.get("provider_event_key", r.record_key) for r in rows)
            logical = {}
            for row in rows:
                key = row.payload.get("provider_event_key", row.record_key)
                if key not in logical or (row.observed_at, row.ingested_at, str(row.id)) > (
                    logical[key].observed_at,
                    logical[key].ingested_at,
                    str(logical[key].id),
                ):
                    logical[key] = row

            def latency(values):
                values = sorted(values)
                if not values:
                    return {"n": 0, "p50": None, "p95": None, "max": None}
                q = quantiles(values, n=100, method="inclusive") if len(values) > 1 else values * 99
                return {"n": len(values), "p50": q[49], "p95": q[94], "max": max(values)}

            extra.update(
                sold_rows=len(rows),
                logical_sold=len(logical),
                versions_per_event=dict(Counter(versions.values())),
                correction_or_duplicate_versions=sum(n - 1 for n in versions.values()),
                mapped=sum(r.gift_id is not None for r in logical.values()),
                unmapped=sum(r.gift_id is None for r in logical.values()),
                known_collection=sum(r.source_collection_id is not None for r in logical.values()),
                outside_verified_scopes=sum(
                    r.source_collection_id not in scopes for r in logical.values()
                ),
                event_to_observed_seconds=latency(
                    [
                        (r.observed_at - r.event_at).total_seconds()
                        for r in logical.values()
                        if r.event_at
                    ]
                ),
                observed_to_ingested_seconds=latency(
                    [(r.ingested_at - r.observed_at).total_seconds() for r in logical.values()]
                ),
            )
            extra["recent_outside_verified_scopes"] = {}
            for hours in (1, 6, 24, 168):
                subset = [
                    r
                    for r in logical.values()
                    if r.event_at and cutoff - timedelta(hours=hours) <= r.event_at <= cutoff
                ]
                extra["recent_outside_verified_scopes"][str(hours)] = {
                    "sales": len(subset),
                    "outside": sum(r.source_collection_id not in scopes for r in subset),
                }
    except Exception as exc:
        extra["error_type"] = type(exc).__name__
    finally:
        await engine.dispose()
    report["database_supplement"] = extra
    destination = Path("docs/evidence/getgems-liquidity-audit-2026-10-19.json")
    destination.parent.mkdir(exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(extra, default=str))


async def coverage_supplement():
    """At most five extra GETs; exact scope share in the original fixed time window."""
    from datetime import datetime

    path = Path("docs/evidence/getgems-liquidity-audit-2026-10-19.json")
    report = json.loads(path.read_text())
    cfg = Settings()
    engine, sessions = status_database(cfg)
    try:
        async with sessions() as session:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(text("SET LOCAL statement_timeout='8000ms'"))
            scopes = set(
                await session.scalars(
                    select(CollectionAlias.source_collection_id).where(
                        CollectionAlias.source == "getgems"
                    )
                )
            )
    finally:
        await engine.dispose()
    cutoff = datetime.fromisoformat(report["cutoff"])
    api = getgems_read.ReadApi(cfg.getgems_api_key, request_gap_seconds=2)
    sold = {}
    cursor = None
    calls = 0
    try:
        for _ in range(4):
            r = await api.read(
                "/v1/nfts/history/gifts",
                limit=100,
                after=cursor,
                min_time=int((cutoff - timedelta(minutes=10)).timestamp() * 1000),
                max_time=int(cutoff.timestamp() * 1000),
            )
            calls += 1
            if r.get("status") != "OK":
                raise ValueError("READ_UNAVAILABLE")
            response = r.pop("payload")["response"]
            for item in response.get("items", []):
                if item.get("typeData", {}).get("type") == "sold":
                    fact = history_fact(item, utcnow(), "audit")
                    sold[fact["payload"]["provider_event_key"]] = item.get("collectionAddress")
            cursor = response.get("cursor")
            if not cursor:
                break
        r = await api.read("/v1/gifts/collections/top", limit=10, kind="day")
        calls += 1
        top = r.pop("payload", {}).get("response", {}).get("items", [])
        report["live_scope_supplement"] = {
            "read_calls": calls,
            "window_cutoff": cutoff.isoformat(),
            "window_minutes": 10,
            "complete": not bool(cursor),
            "sold": len(sold),
            "outside_verified_scopes": sum(c not in scopes for c in sold.values()),
            "outside_verified_fraction": sum(c not in scopes for c in sold.values()) / len(sold)
            if sold
            else None,
            "top_n": len(top),
            "top_inside_verified": sum(i.get("address") in scopes for i in top),
        }
    finally:
        await api.close()
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report["live_scope_supplement"]))


async def metadata_supplement():
    """Four read-only shape probes; serialize only safe market numerics and field names."""
    report = json.loads(Path("docs/evidence/getgems-liquidity-audit-2026-10-19.json").read_text())
    collection = next(
        e["endpoint"].rsplit("/", 1)[1]
        for e in report["endpoints"]
        if "/offers/collection/" in e["endpoint"]
    )
    api = getgems_read.ReadApi(Settings().getgems_api_key, request_gap_seconds=2)
    output = []
    try:
        for route in (
            "/v1/collection/stats/",
            "/v1/collection/attributes/",
            "/v1/collection/basic-info/",
            "/v1/offers/collection/",
        ):
            result = await api.read(
                route + collection, **({"limit": 10} if "/offers/" in route else {})
            )
            payload = result.pop("payload", {})
            response = payload.get("response", {}) if isinstance(payload, dict) else {}
            result["response_fields"] = sorted(response) if isinstance(response, dict) else []
            allowed = {
                "floorPrice",
                "floorPriceNano",
                "totalVolumeSold",
                "totalVolumeSoldNano",
                "itemsCount",
                "holders",
                "currency",
            }
            result["numeric_metadata"] = {
                k: v
                for k, v in response.items()
                if k in allowed and isinstance(v, (int, float, str, type(None)))
            }
            items = response.get("items", []) if isinstance(response, dict) else []
            if "/offers/" in route:
                now_ms = int(utcnow().timestamp() * 1000)
                result["offer_sample"] = {
                    "n": len(items),
                    "expired": sum(
                        isinstance(i.get("finishAt"), int) and i["finishAt"] <= now_ms
                        for i in items
                    ),
                    "attribute_restricted": sum(bool(i.get("attributes")) for i in items),
                    "fee_algebra_matches": sum(
                        all(
                            k in i for k in ("fullPrice", "profitPrice", "feePrice", "royaltyPrice")
                        )
                        and Decimal(i["fullPrice"])
                        == Decimal(i["profitPrice"])
                        + Decimal(i["feePrice"])
                        + Decimal(i["royaltyPrice"])
                        for i in items
                    ),
                }
            output.append(result)
    finally:
        await api.close()
    report["metadata_supplement"] = output
    Path("docs/evidence/getgems-liquidity-audit-2026-10-19.json").write_text(
        json.dumps(report, indent=2, default=str), encoding="utf-8"
    )
    print(json.dumps(output, default=str))


def numeric_sample(item):
    """Numbers, currencies and shapes only; no owners/addresses/private responses."""
    clean = safe_item(item)
    fields = (
        "currency",
        "price",
        "priceNano",
        "fullPrice",
        "profitPrice",
        "feePrice",
        "royaltyPrice",
        "marketplaceFee",
        "royaltyAmount",
        "finishAt",
        "isCollectionOffer",
        "isOffchain",
        "maxQuantity",
        "purchasedQuantity",
    )
    sample = {k: clean[k] for k in fields if k in clean}
    for k in ("sale", "typeData"):
        if isinstance(clean.get(k), dict):
            sample[k] = {f: clean[k][f] for f in fields + ("type",) if f in clean[k]}
    if "attributes" in clean:
        sample["attribute_types"] = sorted(
            {a.get("traitType", a.get("trait_type", "unknown")) for a in clean["attributes"]}
        )
    data = item.get("typeData", {})
    sample["actor_fields"] = {
        k: "valid_address"
        if isinstance(data.get(k), str) and getgems_read.ADDRESS.fullmatch(data[k])
        else "null_or_invalid"
        for k in ("oldOwner", "newOwner")
        if k in data
    }
    return sample


async def database_audit(cfg, cutoff):
    engine, sessions = status_database(cfg)
    result = {"cutoff": cutoff.isoformat(), "queries": {}}
    try:
        async with sessions() as session:
            await session.execute(text("SET LOCAL statement_timeout='8000ms'"))
            rows = (
                await session.scalars(
                    select(MarketplaceEvidence)
                    .where(
                        MarketplaceEvidence.source == "getgems",
                        MarketplaceEvidence.observed_at >= cutoff - timedelta(days=7),
                        MarketplaceEvidence.observed_at <= cutoff,
                        MarketplaceEvidence.ingested_at <= cutoff,
                        MarketplaceEvidence.kind == "history_sold",
                    )
                    .order_by(MarketplaceEvidence.observed_at.desc())
                    .limit(50001)
                )
            ).all()
            logical = {}
            for row in rows[:50000]:
                key = row.payload.get("provider_event_key", row.record_key)
                if key not in logical or (row.observed_at, row.ingested_at, str(row.id)) > (
                    logical[key].observed_at,
                    logical[key].ingested_at,
                    str(logical[key].id),
                ):
                    logical[key] = row
            priced = 0
            currencies = Counter()
            outside = 0
            configured = {s.source_collection_id for s in cfg.getgems_collections}
            windows = {}
            for row in logical.values():
                d = row.payload.get("data", {}).get("typeData", {})
                currencies[str(d.get("currency"))] += 1
                try:
                    p = Decimal(str(d.get("price")))
                    priced += p.is_finite() and p > 0
                except InvalidOperation:
                    pass
                outside += row.source_collection_id not in configured
            for name, delta in (
                ("10m", timedelta(minutes=10)),
                ("1h", timedelta(hours=1)),
                ("6h", timedelta(hours=6)),
                ("24h", timedelta(days=1)),
                ("7d", timedelta(days=7)),
            ):
                selected = [
                    r
                    for r in logical.values()
                    if r.event_at and cutoff - delta <= r.event_at <= cutoff
                ]
                volumes = {}
                for row in selected:
                    d = row.payload.get("data", {}).get("typeData", {})
                    try:
                        p = Decimal(str(d.get("price")))
                        if p.is_finite() and p > 0 and isinstance(d.get("currency"), str):
                            c = d["currency"]
                            volumes[c] = volumes.get(c, Decimal(0)) + p
                    except InvalidOperation:
                        pass
                windows[name] = {
                    "sales": len(selected),
                    "volume_provider_price": {k: str(v) for k, v in volumes.items()},
                    "unique_nfts": len({r.source_asset_id for r in selected}),
                    "active_collections": len({r.source_collection_id for r in selected}),
                }
            result.update(
                status="OK",
                sampled_rows=len(rows[:50000]),
                capped=len(rows) > 50000,
                logical_sold=len(logical),
                priced_sold=priced,
                currencies=dict(currencies),
                outside_configured_scopes=outside,
                mapped=sum(r.gift_id is not None for r in logical.values()),
                windows=windows,
                event_keys=sorted(logical),
            )
    except Exception as exc:
        result.update(status="READ_UNAVAILABLE", error_type=type(exc).__name__)
    finally:
        await engine.dispose()
    return result


async def main():
    cfg = Settings()
    OUTPUT.mkdir(exist_ok=True)
    cutoff = utcnow()
    report = {
        "cutoff": cutoff.isoformat(),
        "paper_only": True,
        "write_calls": 0,
        "configured_scopes": len(cfg.getgems_collections),
        "endpoints": [],
    }
    baseline = await database_audit(cfg, cutoff)
    db_keys = set(baseline.pop("event_keys", []))
    report["database"] = baseline
    api = getgems_read.ReadApi(cfg.getgems_api_key, request_gap_seconds=2)
    collections = []
    nfts = []
    event_keys = set()
    sold = []
    try:

        async def probe(path, **params):
            r = await api.read(path, **params)
            p = r.pop("payload", None)
            response = p.get("response", {}) if isinstance(p, dict) else {}
            items = response.get("items", []) if isinstance(response, dict) else []
            items = items if isinstance(items, list) else []
            r.update(
                items=len(items),
                api_success=p.get("success") if isinstance(p, dict) else None,
                cursor_present=bool(response.get("cursor"))
                if isinstance(response, dict)
                else False,
                response_type=response.get("type") if isinstance(response, dict) else None,
                samples=[numeric_sample(i) for i in items[:3] if isinstance(i, dict)],
            )
            report["endpoints"].append(r)
            return response, items

        await probe("/v1/server-status")
        cursor = None
        for _ in range(4):
            resp, items = await probe("/v1/gifts/collections", limit=100, after=cursor)
            collections.extend(
                i["address"]
                for i in items
                if isinstance(i.get("address"), str)
                and getgems_read.ADDRESS.fullmatch(i["address"])
            )
            cursor = resp.get("cursor") if isinstance(resp, dict) else None
            if not cursor:
                break
        report["registry"] = {"collections": len(set(collections)), "complete": not bool(cursor)}
        await probe("/v1/gifts/collections/top", limit=10, kind="day")
        cursor = None
        for _ in range(8):
            resp, items = await probe(
                "/v1/nfts/history/gifts",
                limit=100,
                after=cursor,
                min_time=int((cutoff - timedelta(minutes=10)).timestamp() * 1000),
                max_time=int(cutoff.timestamp() * 1000),
            )
            for i in items:
                try:
                    f = history_fact(i, utcnow(), "/v1/nfts/history/gifts")
                    event_keys.add(f["payload"]["provider_event_key"])
                    if f["kind"] == "history_sold":
                        sold.append(i)
                except (ValueError, TypeError, KeyError):
                    pass
            cursor = resp.get("cursor") if isinstance(resp, dict) else None
            if not cursor:
                break
        sold_keys = {
            history_fact(i, utcnow(), "audit")["payload"]["provider_event_key"] for i in sold
        }
        report["fixed_window"] = {
            "minutes": 10,
            "events": len(event_keys),
            "complete": not bool(cursor),
            "logical_sold": len(sold_keys),
            "missing_from_db_at_cutoff": len(sold_keys - db_keys),
            "interpretation": "capture gaps OR not yet ingested at cutoff; not final loss",
        }
        report["sold_samples"] = [numeric_sample(i) for i in sold[:5]]
        _, items = await probe("/v1/nfts/offchain/on-sale/gifts", limit=20)
        nfts.extend(
            i["address"]
            for i in items
            if isinstance(i.get("address"), str) and getgems_read.ADDRESS.fullmatch(i["address"])
        )
        candidates = list(dict.fromkeys([i.get("collectionAddress") for i in sold] + collections))
        candidates = [
            c for c in candidates if isinstance(c, str) and getgems_read.ADDRESS.fullmatch(c)
        ]
        if candidates:
            c = candidates[0]
            for route in (
                "/v1/collection/history/",
                "/v1/nfts/on-sale/",
                "/v1/nfts/offchain/on-sale/",
                "/v1/nfts/collection/",
                "/v1/offers/collection/",
            ):
                await probe(route + c, limit=10)
            for route in (
                "/v1/collection/attributes/",
                "/v1/collection/basic-info/",
                "/v1/collection/stats/",
                "/v1/collection/stats-count/",
            ):
                await probe(route + c)
        if nfts:
            for route in ("/v1/nft/", "/v1/nft/history/", "/v1/offers/nft/"):
                await probe(route + nfts[0], limit=10 if route != "/v1/nft/" else 1)
        # Isolated audit-process exception, after official schema validation.
        # The installed/runtime allowlist is not changed.
        getgems_read.STATIC_PARAMETERS["/v1/nfts/updates"] = getgems_read.PAGE
        try:
            resp, items = await probe("/v1/nfts/updates", limit=100)
            report["updates"] = {
                "sample": len(items),
                "known_gift_collections": sum(
                    i.get("collectionAddress") in collections for i in items
                ),
                "production_allowlisted": False,
                "universe": "global NFT updates, not gift filtered",
            }
            if isinstance(resp, dict) and resp.get("cursor"):
                await probe("/v1/nfts/updates", limit=100, after=resp["cursor"])
        finally:
            getgems_read.STATIC_PARAMETERS.pop("/v1/nfts/updates", None)
    finally:
        await api.close()
        (OUTPUT / "audit.json").write_text(
            json.dumps(report, indent=2, default=str), encoding="utf-8"
        )
    print(
        json.dumps(
            {
                "report": str(OUTPUT / "audit.json"),
                "db_status": baseline["status"],
                "endpoints": len(report["endpoints"]),
                "sold_live": len(sold),
            }
        )
    )


if __name__ == "__main__":
    import sys

    asyncio.run(
        coverage_supplement()
        if "--coverage" in sys.argv
        else metadata_supplement()
        if "--metadata" in sys.argv
        else supplement()
        if "--supplement" in sys.argv
        else main()
    )
