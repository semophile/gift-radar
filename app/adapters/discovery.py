"""Bounded read-only scope discovery; two official gift checks precede every new mapping."""

import argparse
import asyncio
import json
import logging
from collections import defaultdict
from pathlib import Path

from sqlalchemy import select, text

from app.adapters.mapping_smoke import SLUG, verify_portals, verify_tonnel
from app.adapters.portals import PortalsAdapter
from app.adapters.telegram import TelegramAdapter
from app.adapters.tonnel import TonnelAdapter
from app.config import MarketScope, Settings
from app.db import database
from app.domain import Collection, utcnow
from app.models import CollectionAlias, SystemEvent
from app.repository import (
    persist_cooldown,
    put_catalogue,
    put_collection_mappings,
    source_cooldown_until,
    verified_settings,
)

LOCKS = (719304201, 719304202, 719304203)


def confirmed_scope(checks: list[dict], known_catalogue: set[str], evidence: str) -> MarketScope:
    if len(checks) < 2:
        raise ValueError("two_independent_gifts_required")
    first = checks[0]
    keys = {
        (
            c["source"],
            c["source_collection_id"],
            c["telegram"]["base_gift_id"],
            c["telegram"]["title"],
        )
        for c in checks
    }
    if len(keys) != 1 or len({c["telegram"]["unique_gift_id"] for c in checks}) < 2:
        raise ValueError("conflicting_or_replayed_mapping_evidence")
    if len({c["telegram"]["number"] for c in checks}) < 2:
        raise ValueError("distinct_verified_serials_required")
    base_id = first["telegram"]["base_gift_id"]
    if base_id not in known_catalogue:
        raise ValueError("base_id_not_in_official_catalogue")
    return MarketScope(
        collection_id=base_id,
        source_collection_id=first["source_collection_id"],
        name=first["telegram"]["title"],
        mapping_evidence=evidence,
    )


async def discover(settings: Settings | None = None, *, force=False) -> dict:
    cfg = settings or Settings()
    engine, sessions = database(cfg)
    clients = []
    try:
        async with engine.begin() as guard:
            for key in LOCKS:
                if not await guard.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key}
                ):
                    return {"status": "already_running"}
            async with sessions() as s:
                for source in ("telegram", "portals", "tonnel"):
                    until = await source_cooldown_until(s, source)
                    if until and until > utcnow():
                        return {"status": "source_cooldown", "source": source}
                last = await s.scalar(
                    select(SystemEvent.observed_at)
                    .where(
                        SystemEvent.kind.in_(
                            ("scope_discovery_completed", "scope_discovery_failed")
                        )
                    )
                    .order_by(SystemEvent.observed_at.desc())
                    .limit(1)
                )
                if (
                    not force
                    and last
                    and (utcnow() - last).total_seconds() < cfg.discovery_interval_seconds
                ):
                    return {"status": "not_due"}
                cfg = await verified_settings(s, cfg)
                existing = {
                    (a.source, a.source_collection_id)
                    for a in (await s.scalars(select(CollectionAlias))).all()
                }
            cfg = cfg.model_copy(update={"max_retries": 0})
            telegram, portals, tonnel = (
                TelegramAdapter(cfg),
                PortalsAdapter(cfg),
                TonnelAdapter(cfg),
            )
            clients = [telegram, portals, tonnel]
            catalogue = await telegram.get_collections()
            async with sessions.begin() as s:
                await put_catalogue(s, "telegram", catalogue)
            base_ids = {c.id for c in catalogue}
            candidates = defaultdict(list)
            failures: dict[str, int] = defaultdict(int)
            for page in range(cfg.discovery_pages):
                data = await portals.http.request(
                    "GET",
                    portals.endpoint,
                    params={
                        "offset": page * 20,
                        "limit": 20,
                        "status": "listed",
                        "exclude_bundled": "true",
                        "premarket_status": "without_premarket",
                    },
                )
                rows = data.get("results")
                if not isinstance(rows, list) or len(rows) > 20:
                    raise ValueError("discovery_shape_invalid")
                for row in rows:
                    if isinstance(row, dict) and isinstance(row.get("collection_id"), str):
                        candidates[row["collection_id"]].append(row)
                if len(rows) < 20:
                    break
            # Existing Portals routes provide official anchors for missing Tonnel scopes.
            known_tonnel = {s.collection_id for s in cfg.tonnel_collections}
            for scope in cfg.portals_collections:
                if scope.collection_id in known_tonnel:
                    continue
                data = await portals.http.request(
                    "GET",
                    portals.endpoint,
                    params={
                        "offset": 0,
                        "limit": 3,
                        "status": "listed",
                        "collection_ids": scope.source_collection_id,
                        "exclude_bundled": "true",
                        "premarket_status": "without_premarket",
                    },
                )
                if isinstance(data.get("results"), list):
                    candidates[scope.source_collection_id].extend(data["results"])
            checked = []
            new: dict[str, list[MarketScope]] = {"portals": [], "tonnel": []}
            anchors = {}
            stamp = utcnow().strftime("%Y%m%dT%H%M%S%fZ")
            evidence_path = f"docs/evidence/phase5-discovery-{stamp}.json"
            for route, rows in sorted(candidates.items()):
                is_new = ("portals", route) not in existing
                if is_new and len(new["portals"]) >= cfg.discovery_max_new_scopes:
                    continue
                # Known Tonnel routes need no repeated expensive mapping verification.
                old_scope = next(
                    (s for s in cfg.portals_collections if s.source_collection_id == route), None
                )
                if not is_new and old_scope and old_scope.collection_id in known_tonnel:
                    continue
                proofs, serials = [], set()
                for row in rows:
                    slug = row.get("tg_id")
                    if not isinstance(slug, str) or not SLUG.fullmatch(slug) or slug in serials:
                        continue
                    try:
                        official = await telegram.get_gift(slug)
                        proof = verify_portals(row, official.gift)
                        if proof["source_collection_id"] != route:
                            raise ValueError("route_mismatch")
                        proofs.append(proof)
                        serials.add(slug)
                        if len(proofs) >= 2:
                            break
                    except Exception as exc:
                        failures[type(exc).__name__] += 1
                try:
                    scope = confirmed_scope(proofs, base_ids, evidence_path)
                except ValueError:
                    failures["unverified_portals_candidate"] += 1
                    continue
                checked.extend(proofs)
                anchors[scope.collection_id] = proofs[0]
                if is_new:
                    new["portals"].append(scope)
            for base_id, anchor in sorted(anchors.items()):
                route = f"telegram-base:{base_id}"
                if ("tonnel", route) in existing or len(
                    new["tonnel"]
                ) >= cfg.discovery_max_new_scopes:
                    continue
                try:
                    rows = await tonnel.http.request(
                        "POST",
                        tonnel.endpoint,
                        json={
                            "page": 1,
                            "limit": 10,
                            "ref": 0,
                            "price_range": None,
                            "user_auth": cfg.tonnel_auth_data.get_secret_value()
                            if cfg.tonnel_auth_data
                            else "",
                            "filter": json.dumps(
                                {
                                    "price": {"$exists": True},
                                    "buyer": {"$exists": False},
                                    "asset": "TON",
                                    "gift_name": anchor["telegram"]["title"],
                                }
                            ),
                            "sort": json.dumps({"message_post_time": -1, "gift_id": -1}),
                        },
                    )
                    if not isinstance(rows, list) or len(rows) > 10:
                        raise ValueError("tonnel_discovery_shape_invalid")
                    proofs, seen = [], set()
                    from app.adapters.mapping_smoke import tonnel_query_slug

                    for row in rows:
                        try:
                            proposal = MarketScope(
                                collection_id=base_id,
                                source_collection_id=route,
                                name=anchor["telegram"]["title"],
                                mapping_evidence="unpersisted_candidate",
                            )
                            tonnel.normalize(row, proposal, utcnow())
                            slug = tonnel_query_slug(row, anchor)
                            if slug in seen:
                                continue
                            official = await telegram.get_gift(slug)
                            proof = verify_tonnel(row, official.gift, anchor)
                            proof["capture_kind"] = "direct_read_only_query"
                            proofs.append(proof)
                            seen.add(slug)
                            if len(proofs) >= 2:
                                break
                        except Exception as exc:
                            failures[type(exc).__name__] += 1
                    scope = confirmed_scope(proofs, base_ids, evidence_path)
                    new["tonnel"].append(scope)
                    checked.extend(proofs)
                except Exception as exc:
                    failures[type(exc).__name__] += 1
            report = {
                "status": "verified_read_only_discovery",
                "verified_at": utcnow().isoformat(),
                "catalogue_count": len(catalogue),
                "catalogue": [c.model_dump() for c in catalogue],
                "checks": checked,
                "new_scopes": {s: [x.model_dump() for x in scopes] for s, scopes in new.items()},
                "candidate_failures": dict(failures),
                "evidence": evidence_path,
                "scopes_not_inferred_from_display_names": True,
                "complete_market_coverage": False,
            }
            path = Path(evidence_path)
            await asyncio.to_thread(path.write_text, json.dumps(report, indent=2), encoding="utf-8")
            async with sessions.begin() as s:
                for source, scopes in new.items():
                    await put_catalogue(
                        s, source, [Collection(id=x.collection_id, name=x.name) for x in scopes]
                    )
                    await put_collection_mappings(s, source, scopes)
                s.add(
                    SystemEvent(
                        source="discovery",
                        kind="scope_discovery_completed",
                        observed_at=utcnow(),
                        details={
                            "code": "verified",
                            "evidence": evidence_path,
                            "new_scope_count": sum(len(v) for v in new.values()),
                            "catalogue_count": len(catalogue),
                        },
                    )
                )
            return report
    finally:
        try:
            if clients:
                async with sessions.begin() as s:
                    for client in clients:
                        await persist_cooldown(s, client.source, client.cooldown_remaining_seconds)
        finally:
            for client in clients:
                await client.close()
            await engine.dispose()


async def run_discovery(settings: Settings):
    while True:
        try:
            await discover(settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Credentials and provider exception bodies must not reach logs.
            engine, sessions = database(settings)
            try:
                async with sessions.begin() as s:
                    s.add(
                        SystemEvent(
                            source="discovery",
                            kind="scope_discovery_failed",
                            observed_at=utcnow(),
                            details={"code": type(exc).__name__},
                        )
                    )
            except Exception:
                pass  # Database outages cannot be written to the same failed database.
            finally:
                await engine.dispose()
        await asyncio.sleep(60)


def main():
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(
        description="Verify read-only scopes with official Telegram gifts"
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        report = asyncio.run(discover(force=args.force))
        print(
            json.dumps(
                {
                    k: report[k]
                    for k in ("status", "catalogue_count", "evidence", "new_scopes")
                    if k in report
                }
            )
        )
    except Exception as exc:
        print(json.dumps({"status": "BLOCKED", "code": type(exc).__name__}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
