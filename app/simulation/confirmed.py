"""Fail-closed paper fills. No production proof producer is assumed to exist."""

from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, Field, StrictBool, model_validator

from app.analytics.engine import View, price
from app.analytics.models import available_at
from app.domain import Canonical
from app.simulation.models import Fill, Order, Position, Strategy
from app.simulation.signals import evidence, identity_conflicts


class ConfirmedPaperEvidence(Canonical):
    id: str = Field(min_length=1, max_length=128)
    kind: Literal["buyable_fixed_listing", "fixed_price_execution_receipt"]
    gift_id: str
    listing_id: str
    source: str
    native_currency: Literal["TON", "XTR"]
    native_price: Decimal = Field(gt=0, allow_inf_nan=False)
    event_at: AwareDatetime
    observed_at: AwareDatetime
    ingested_at: AwareDatetime
    contract_verified: StrictBool = False
    identity_verified: StrictBool = False
    fixed_price_proven: StrictBool = False
    purchase_available: StrictBool = False
    transaction_succeeded: StrictBool = False
    offer_or_auction_ruled_out: StrictBool = False

    @model_validator(mode="after")
    def consistent_clocks(self):
        if not self.event_at <= self.observed_at <= self.ingested_at:
            raise ValueError("confirmation_event_and_knowledge_clocks_required")
        return self


def confirmed_fill(
    view: View,
    order: Order,
    strategy: Strategy,
    position: Position | None,
    proofs: tuple[ConfirmedPaperEvidence, ...],
) -> tuple[Fill | None, str]:
    proofs = tuple(
        proof
        for proof in proofs
        if proof.event_at <= proof.observed_at <= proof.ingested_at <= view.at
    )
    if not proofs:
        return None, "confirmed_availability_or_execution_evidence_unavailable"
    quotes = [
        quote
        for quote in view.data.quotes
        if quote.listing_id == order.listing_id
        and quote.gift_id == order.gift_id
        and quote.number == order.number
        and quote.source == order.source
        and quote.collection_id == view.collection_id
        and quote.currency == view.currency
        and available_at(quote.observed_at, quote.ingested_at) <= view.at
        and view.verified(quote)
    ]
    if not quotes or order.gift_id in identity_conflicts(view):
        return None, "confirmed_fill_identity_not_verified"
    if order.side == "sell" and (
        position is None
        or position.state != "open"
        or position.currency != view.currency
        or position.gift_id != order.gift_id
        or position.listing_id != order.listing_id
        or position.source != order.source
    ):
        return None, "confirmed_exit_requires_matching_open_position"
    known = [
        proof
        for proof in proofs
        if proof.gift_id == order.gift_id
        and proof.listing_id == order.listing_id
        and proof.source == order.source
        and proof.native_currency == view.currency
        and proof.event_at >= order.created_at
        and available_at(proof.observed_at, proof.ingested_at) <= view.at
        and proof.contract_verified
        and proof.identity_verified
        and proof.fixed_price_proven
    ]
    for proof in sorted(known, key=lambda p: (p.event_at, p.ingested_at, p.id)):
        if order.side == "buy":
            quote = next((q for q in view.fresh if q.listing_id == order.listing_id), None)
            if (
                proof.kind != "buyable_fixed_listing"
                or not proof.purchase_available
                or quote is None
                or quote.gift_id != order.gift_id
                or quote.source != order.source
                or quote.number != order.number
                or not view.verified(quote)
                or quote.listing_id in view.outlier_ids
                or price(quote) != proof.native_price
                or proof.native_price > order.limit_ask
                or (view.at - proof.observed_at).total_seconds()
                > strategy.analytics.stale_after_seconds
            ):
                continue
        else:
            if (
                proof.kind != "fixed_price_execution_receipt"
                or not proof.transaction_succeeded
                or not proof.offer_or_auction_ruled_out
                or position is None
                or proof.event_at <= position.opened_at
                or proof.native_price < order.limit_ask
            ):
                continue
        return Fill(
            at=view.at,
            price=proof.native_price,
            evidence=tuple(evidence(view, q) for q in quotes[-1:]),
            assumptions=(
                "simulation_only",
                "evidence_refers_to_market_not_our_actual_trade",
                "real_fees_unknown",
                "no_wallet_or_transfer",
            ),
            mode="confirmed-evidence-only",
            actual_execution_confirmed=False,
            market_execution_evidence_confirmed=order.side == "sell",
            confirmation_ids=(proof.id,),
        ), "evidence_backed_hypothetical_fill"
    return None, "strict_native_confirmation_missing_or_ineligible"
