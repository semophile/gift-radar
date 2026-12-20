"""Reconstruct observational lifecycles without turning disappearances into sales."""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from app.analytics.models import QuoteFact, ScanFact
from app.sales.models import (
    Lifecycle,
    LifecycleEvent,
    OfficialSaleFact,
    SalePolicy,
    SalesDataset,
    known,
)


def execution_price(
    sale: OfficialSaleFact,
    quotes: list[QuoteFact],
    at: datetime,
    policy: SalePolicy,
) -> Decimal | None:
    proof = sale.receipt
    if (
        proof is None
        or not proof.fixed_price_receipt_verified
        or not proof.offer_or_auction_excluded
        or not proof.directly_linked_to_gift_and_listing
        or proof.event_at != sale.event_at
        or not known(proof.observed_at, proof.ingested_at, at)
        or proof.event_at > proof.observed_at
        or proof.observed_at > proof.ingested_at
    ):
        return None
    before = sorted(
        (
            q
            for q in quotes
            if q.listing_id == proof.listing_id
            and q.gift_id == sale.gift_id
            and q.observed_at < sale.event_at
            and q.ingested_at <= sale.event_at
            and q.currency == proof.currency
        ),
        key=lambda q: (q.observed_at, q.ingested_at),
    )
    if len(before) < 2 or len({q.run_id for q in before[-2:]}) < 2:
        return None
    last = before[-2:]
    if (
        any(q.status != "listed" or not q.identity_verified or q.price != proof.price for q in last)
        or any(
            q.identity_verified_at is None or q.identity_verified_at > sale.event_at for q in last
        )
        or (sale.event_at - last[-1].observed_at).total_seconds() > policy.stale_after_seconds
    ):
        return None
    # Receipt supplies the price. Stable asks alone never reach this return.
    return proof.price


def reconstruct(
    data: SalesDataset, at: datetime, policy: SalePolicy | None = None
) -> tuple[Lifecycle, ...]:
    policy = policy or SalePolicy()
    raw_groups: dict[str, list[QuoteFact]] = defaultdict(list)
    for q in data.analytics.quotes:
        if known(q.observed_at, q.ingested_at, at):
            raw_groups[q.listing_id].append(q)
    groups: dict[str, list[QuoteFact]] = defaultdict(list)
    for listing_id, candidates in raw_groups.items():
        prior_verified: QuoteFact | None = None
        for q in sorted(candidates, key=lambda q: (q.observed_at, q.ingested_at)):
            verified = (
                q.identity_verified
                and q.identity_verified_at is not None
                and (q.identity_verified_at <= at)
            )
            if verified:
                prior_verified = q
            elif not (
                q.status == "missing_unconfirmed"
                and prior_verified is not None
                and q.gift_id == prior_verified.gift_id
                and q.collection_id == prior_verified.collection_id
                and q.source == prior_verified.source
                and q.currency == prior_verified.currency
            ):
                continue
            # Absence records have no URL/identity payload. The immutable listing reference
            # inherits an earlier verified presence, never an unrelated gift or future alias.
            groups[listing_id].append(q)
    scans: dict[tuple[str, str, str, str], ScanFact] = {}
    for scan_record in sorted(data.analytics.scans, key=lambda s: (s.observed_at, s.ingested_at)):
        if known(scan_record.observed_at, scan_record.ingested_at, at):
            scans[
                (
                    scan_record.run_id,
                    scan_record.source,
                    scan_record.collection_id,
                    scan_record.currency,
                )
            ] = scan_record

    def complete_scan(q: QuoteFact) -> bool:
        scope = (q.run_id, q.source, q.collection_id)
        exact = scans.get((*scope, q.currency))
        # NONE is an explicitly empty collection scan, only a fallback when this run
        # has no currency-specific record. An exact partial result remains partial.
        scan = exact if exact is not None else scans.get((*scope, "NONE"))
        return bool(scan and scan.complete)

    sales = {
        s.id: s for s in data.sales if known(s.observed_at, s.ingested_at, at) and s.event_at <= at
    }
    results = []
    for listing_id, quotes in sorted(groups.items()):
        partial = any(not complete_scan(q) for q in quotes)
        # A partial scan's absence is no observation of this gift. It must not erase
        # the prior presence, freshen its timestamp, or manufacture a relisting.
        quotes = [q for q in quotes if q.status != "missing_unconfirmed" or complete_scan(q)]
        if not quotes:
            continue
        quotes.sort(key=lambda q: (q.observed_at, q.ingested_at, q.run_id))
        first, latest = quotes[0], quotes[-1]
        events: list[LifecycleEvent] = []
        seen_missing = False
        relisted = repriced = 0
        changed = None
        prior_price = None
        last_listed = None
        for q in quotes:
            if q.status == "missing_unconfirmed":
                if not seen_missing:
                    events.append(
                        LifecycleEvent(
                            classification="UNLISTED_AMBIGUOUS",
                            event_at=None,
                            observed_at=q.observed_at,
                            ingested_at=q.ingested_at,
                            evidence_ids=(q.snapshot_id or q.run_id,),
                            limitations=("disappearance_not_sale", "actual_delisted_at_unknown"),
                        )
                    )
                seen_missing = True
            elif q.status == "listed":
                if seen_missing:
                    relisted += 1
                    events.append(
                        LifecycleEvent(
                            classification="RELISTED",
                            event_at=None,
                            observed_at=q.observed_at,
                            ingested_at=q.ingested_at,
                            evidence_ids=(q.snapshot_id or q.run_id,),
                            limitations=("relisting_not_second_sale",),
                        )
                    )
                if last_listed and q.price != prior_price:
                    repriced += 1
                    changed = q.observed_at
                prior_price, last_listed, seen_missing = q.price, q, False
        owners = [
            o
            for o in data.owners
            if o.gift_id == first.gift_id and known(o.observed_at, o.ingested_at, at)
        ]
        owners.sort(key=lambda o: (o.observed_at, o.ingested_at, o.id))
        for o in owners:
            if o.owner_changed:
                events.append(
                    LifecycleEvent(
                        classification="OWNER_CHANGED",
                        event_at=None,
                        observed_at=o.observed_at,
                        ingested_at=o.ingested_at,
                        evidence_ids=(o.id,),
                        limitations=("owner_change_may_be_transfer_or_gift_not_sale",),
                    )
                )
        applicable = sorted(
            (
                s
                for s in sales.values()
                if s.gift_id == first.gift_id and s.event_at >= first.observed_at
            ),
            key=lambda s: (s.event_at, s.id),
        )
        for s in applicable:
            executed = execution_price(s, quotes, at, policy)
            proof = s.receipt
            events.append(
                LifecycleEvent(
                    classification="CONFIRMED_LISTING_EXECUTION"
                    if executed is not None
                    else "CONFIRMED_OFFICIAL_SALE",
                    event_at=s.event_at,
                    observed_at=s.observed_at,
                    ingested_at=s.ingested_at,
                    evidence_ids=(s.id,),
                    native_execution_price=executed,
                    native_execution_currency=proof.currency
                    if proof and executed is not None
                    else None,
                    limitations=()
                    if executed is not None
                    else (
                        "gift_sale_not_proof_of_execution_of_this_listing",
                        "offer_auction_and_native_execution_price_unknown",
                    ),
                )
            )
            if s.venue == "fragment":
                events.append(
                    LifecycleEvent(
                        classification="FRAGMENT_CONFIRMED",
                        event_at=s.event_at,
                        observed_at=s.observed_at,
                        ingested_at=s.ingested_at,
                        evidence_ids=(s.id,),
                    )
                )
        fresh = (at - latest.observed_at).total_seconds() <= policy.stale_after_seconds
        after_listing_sale = any(s.event_at > latest.observed_at for s in applicable)
        classes: tuple[str, ...]
        if latest.status == "listed" and not after_listing_sale:
            current = "OBSERVED_LISTED" if fresh else "STALE_LAST_OBSERVATION"
            classes = ("ACTIVE_CENSORED",) if fresh else ("STALE_OBSERVATION",)
        elif seen_missing:
            current, classes = "MISSING_UNCONFIRMED", ("UNLISTED_AMBIGUOUS",)
        elif after_listing_sale:
            current, classes = "SALE_REPORTED_LISTING_EXECUTION_UNKNOWN", ()
        else:
            current, classes = "UNKNOWN", ("INSUFFICIENT_EVIDENCE",)
        attributes: dict[str, str] = {}
        for a in sorted(data.analytics.attributes, key=lambda a: (a.observed_at, a.ingested_at)):
            if (
                a.gift_id == first.gift_id
                and a.source == first.source
                and known(
                    a.observed_at,
                    a.ingested_at,
                    at,
                )
            ):
                attributes[a.kind] = a.name
        values = sorted(
            (
                v
                for v in data.values
                if v.gift_id == first.gift_id and known(v.observed_at, v.ingested_at, at)
            ),
            key=lambda v: (v.observed_at, v.ingested_at, v.id),
        )
        value = values[-1] if values else None
        limitations = [
            "observed_coverage_not_full_market",
            "first_seen_not_actual_listing_start",
            "discrete_observations_not_continuous_availability_proof",
            "price_changed_at_is_observation_time_not_proven_repricing_event_time",
        ]
        if partial:
            limitations.append("partial_or_unknown_scans")
        if not fresh:
            limitations.append("stale_listing_observation")
        if value and (at - value.observed_at).total_seconds() > policy.official_stale_after_seconds:
            limitations.append("stale_official_value")
        results.append(
            Lifecycle(
                gift_id=first.gift_id,
                listing_id=listing_id,
                source_listing_id=first.source_listing_id,
                slug=owners[-1].slug
                if owners
                else value.estimates.get("telegram_slug")
                if value
                else None,
                collection_id=first.collection_id,
                source=first.source,
                currency=first.currency,
                attributes=attributes,
                first_seen_at=first.observed_at,
                first_known_at=max(first.observed_at, first.ingested_at),
                last_seen_at=last_listed.observed_at if last_listed else first.observed_at,
                listing_price=last_listed.price if last_listed else None,
                listed_at=first.listed_at,
                price_changed_at=changed,
                observed_age_seconds=Decimal(str((at - first.observed_at).total_seconds())),
                last_observation_age_seconds=Decimal(
                    str((at - latest.observed_at).total_seconds())
                ),
                current_listing_state=current,
                classifications=tuple(
                    dict.fromkeys((*classes, *(e.classification for e in events)))
                ),
                events=tuple(sorted(events, key=lambda e: (e.observed_at, e.classification))),
                confirmed_sale_ids=tuple(s.id for s in applicable),
                relisting_count=relisted,
                repricing_count=repriced,
                known_partial_scan=partial,
                owner_change_count=sum(o.owner_changed for o in owners),
                official_last_sale_event_at=value.reported_sale_event_at if value else None,
                official_last_sale_currency=value.currency if value else None,
                official_last_sale_price_minor=value.reported_sale_price_minor if value else None,
                ingested_at=max(
                    [
                        latest.ingested_at,
                        *(v.ingested_at for v in values),
                        *(o.ingested_at for o in owners),
                        *(s.ingested_at for s in applicable),
                    ]
                ),
                limitations=tuple(limitations),
            )
        )
    return tuple(results)
