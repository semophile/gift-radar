"""Explicit hypothetical fills. Repeated asks never prove an actual execution."""

from decimal import Decimal

from app.analytics.engine import View, price
from app.analytics.models import QuoteFact, available_at
from app.simulation.confirmed import ConfirmedPaperEvidence, confirmed_fill
from app.simulation.models import Fill, Order, Position, Strategy
from app.simulation.signals import evidence, identity_conflicts

D = Decimal


def fill_order(
    view: View,
    order: Order,
    strategy: Strategy,
    position: Position | None = None,
    confirmed_evidence: tuple[ConfirmedPaperEvidence, ...] = (),
) -> tuple[Fill | None, str]:
    if order.state != "pending":
        return None, "order_not_pending"
    if (view.at - order.created_at).total_seconds() < strategy.minimum_fill_latency_seconds:
        return None, "minimum_latency_not_elapsed"
    if view.at > order.expires_at:
        return None, "order_expired"
    if strategy.fill_mode == "confirmed-evidence-only":
        return confirmed_fill(view, order, strategy, position, confirmed_evidence)
    current = next((q for q in view.fresh if q.listing_id == order.listing_id), None)
    if current is None:
        return None, "listing_not_freshly_observed"
    if (
        not view.verified(current)
        or current.gift_id != order.gift_id
        or current.number != order.number
        or current.source != order.source
        or current.gift_id in identity_conflicts(view)
    ):
        return None, "identity_not_verified_or_conflicting"
    if current.listing_id in view.outlier_ids:
        return None, "suspicious_outlier_not_fillable"
    if price(current) <= 0:
        return None, "nonpositive_ask_not_fillable"
    if order.side == "sell" and (
        position is None
        or current.observed_at <= position.opened_at
        or available_at(current.observed_at, current.ingested_at) <= position.opened_at
    ):
        return None, "exit_requires_new_observation_after_entry"

    def eligible(q: QuoteFact) -> bool:
        return (
            q.status == "listed"
            and q.price is not None
            and q.price > 0
            and q.gift_id == order.gift_id
            and q.number == order.number
            and q.source == order.source
            and view.verified(q)
            and (q.price <= order.limit_ask if order.side == "buy" else q.price >= order.limit_ask)
        )

    if not eligible(current):
        return None, "ask_proxy_limit_not_met"
    assumptions = [
        "simulation_only",
        "ask_not_bid_or_confirmed_execution",
        "real_fees_unknown",
        "no_wallet_or_transfer",
    ]
    confirmations = [current]
    if strategy.fill_mode == "optimistic":
        assumptions.append("optimistic_availability_and_execution_assumption")
    else:
        facts = sorted(
            (
                q
                for q in view.data.quotes
                if q.listing_id == order.listing_id
                and q.collection_id == view.collection_id
                and q.currency == view.currency
                and q.observed_at >= order.created_at
                and available_at(q.observed_at, q.ingested_at) <= view.at
            ),
            key=lambda q: (q.observed_at, q.ingested_at, q.run_id),
        )
        chain: list[QuoteFact] = []
        for q in facts:
            if not eligible(q):
                chain = []
                continue
            if (
                chain
                and (q.observed_at - chain[-1].observed_at).total_seconds()
                > view.policy.stale_after_seconds
            ):
                chain = []
            chain.append(q)
        # Replays and two reads within one run are not independent confirmations.
        by_run = {q.run_id: q for q in chain}
        confirmations = sorted(by_run.values(), key=lambda q: (q.observed_at, q.run_id))
        # A later complete scan cannot erase partial confirmation provenance.
        scans = {
            s.run_id: s
            for s in view.data.scans
            if s.source == order.source
            and s.collection_id == view.collection_id
            and s.currency in (view.currency, "NONE")
            and available_at(s.observed_at, s.ingested_at) <= view.at
        }
        partial = any(q.run_id not in scans or not scans[q.run_id].complete for q in confirmations)
        minimum = 2 + int(strategy.fill_mode == "conservative" and partial)
        window = (
            strategy.conservative_window_seconds
            if strategy.fill_mode == "conservative"
            else strategy.observed_window_seconds
        )
        if len(confirmations) < minimum:
            return None, "insufficient_independent_post_intent_observations"
        if (confirmations[-1].observed_at - confirmations[0].observed_at).total_seconds() < window:
            return None, "insufficient_observed_availability_window"
        if position and any(q.observed_at <= position.opened_at for q in confirmations):
            return None, "exit_requires_new_observation_after_entry"
        assumptions.extend(
            (
                "repeated_observations_not_continuous_availability_proof",
                "execution_still_hypothetical",
            )
        )
        if partial:
            assumptions.append("partial_or_unknown_scan")
    fill_price = price(current)
    if strategy.fill_mode == "conservative":
        adjustment = strategy.conservative_price_haircut_bps / 10000
        fill_price *= 1 + adjustment if order.side == "buy" else 1 - adjustment
        assumptions.append("hypothetical_adverse_price_haircut")
    return Fill(
        at=view.at,
        price=fill_price,
        evidence=tuple(evidence(view, q) for q in confirmations),
        assumptions=tuple(assumptions),
        mode=strategy.fill_mode,
    ), "simulated_fill"
