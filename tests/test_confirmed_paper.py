# Imported deterministic fixture is injected intentionally.
# ruff: noqa: F811
from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.analytics.engine import View
from app.simulation.backtest import run_backtest
from app.simulation.confirmed import ConfirmedPaperEvidence
from app.simulation.fills import fill_order
from app.simulation.models import Position, Strategy
from tests.test_simulation import AT, buy, paper_data, quote  # noqa: F401


def proof(data, **changes):
    item = quote(data)
    payload = dict(
        id="synthetic-proof",
        kind="buyable_fixed_listing",
        gift_id=item.gift_id,
        listing_id=item.listing_id,
        source=item.source,
        native_currency="TON",
        native_price=Decimal(80),
        event_at=AT + timedelta(seconds=30),
        observed_at=AT + timedelta(seconds=30),
        ingested_at=AT + timedelta(seconds=30),
        contract_verified=True,
        identity_verified=True,
        fixed_price_proven=True,
        purchase_available=True,
    )
    payload.update(changes)
    return ConfirmedPaperEvidence(**payload)


def strategy():
    return Strategy(fill_mode="CONFIRMED_EVIDENCE_ONLY", step_seconds=60)


def test_old_modes_unchanged_and_strict_mode_fails_closed(paper_data):
    before = paper_data.model_dump_json()
    result = run_backtest(paper_data, "42", "TON", AT, AT + timedelta(seconds=600), strategy())
    assert not result.trades and not result.positions
    assert result.fill_attempt_rejections[
        "confirmed_availability_or_execution_evidence_unavailable"
    ]
    assert result.pnl_classification == "MARK_TO_MODEL" and not result.real_execution
    assert paper_data.model_dump_json() == before


def test_buy_requires_actual_availability_contract_and_stays_simulated(paper_data):
    view = View(paper_data, "42", "TON", AT + timedelta(seconds=60))
    fill, reason = fill_order(
        view, buy(paper_data), strategy(), confirmed_evidence=(proof(paper_data),)
    )
    assert fill is not None and fill.price == Decimal(80)
    assert reason == "evidence_backed_hypothetical_fill"
    assert fill.confirmation_ids == ("synthetic-proof",)
    assert not fill.actual_execution_confirmed and not fill.market_execution_evidence_confirmed
    assert "real_fees_unknown" in fill.assumptions


@pytest.mark.parametrize(
    "change",
    [
        {"contract_verified": False},
        {"identity_verified": False},
        {"fixed_price_proven": False},
        {"purchase_available": False},
        {"native_currency": "XTR"},
        {"gift_id": "different-gift"},
        {"native_price": Decimal(79)},
        {"source": "telegram"},
        {"ingested_at": AT + timedelta(seconds=61)},
    ],
)
def test_wrong_identity_currency_contract_or_future_evidence_cannot_fill(paper_data, change):
    view = View(paper_data, "42", "TON", AT + timedelta(seconds=60))
    assert (
        fill_order(
            view, buy(paper_data), strategy(), confirmed_evidence=(proof(paper_data, **change),)
        )[0]
        is None
    )


def position(data):
    item = quote(data)
    return Position(
        id="p",
        order_id="o",
        signal_id="s",
        gift_id=item.gift_id,
        number=item.number,
        listing_id=item.listing_id,
        source=item.source,
        currency="TON",
        opened_at=AT,
        entry_price=Decimal(80),
    )


def test_sell_cannot_fill_from_ask_increase_or_unqualified_sale(paper_data):
    view = View(paper_data, "42", "TON", AT + timedelta(seconds=180))
    order = buy(paper_data, side="sell", position_id="p")
    for evidence in (
        (),
        (proof(paper_data),),
        (
            proof(
                paper_data,
                kind="fixed_price_execution_receipt",
                transaction_succeeded=True,
                offer_or_auction_ruled_out=False,
                native_price=Decimal(110),
            ),
        ),
    ):
        assert fill_order(view, order, strategy(), position(paper_data), evidence)[0] is None


def test_strict_native_receipt_allows_only_evidence_backed_simulated_exit(paper_data):
    view = View(paper_data, "42", "TON", AT + timedelta(seconds=180))
    receipt = proof(
        paper_data,
        kind="fixed_price_execution_receipt",
        native_price=Decimal(110),
        transaction_succeeded=True,
        offer_or_auction_ruled_out=True,
    )
    fill, _ = fill_order(
        view,
        buy(paper_data, side="sell", position_id="p"),
        strategy(),
        position(paper_data),
        (receipt,),
    )
    assert fill is not None and fill.market_execution_evidence_confirmed
    assert not fill.actual_execution_confirmed
    with pytest.raises(ValidationError):
        proof(paper_data, native_currency="RUB")


def test_future_confirmation_cannot_change_prior_backtest_or_digest(paper_data):
    end = AT + timedelta(seconds=600)
    prior = run_backtest(paper_data, "42", "TON", AT, end, strategy())
    late = proof(paper_data, ingested_at=end + timedelta(seconds=1))
    result = run_backtest(paper_data, "42", "TON", AT, end, strategy(), (late,))
    assert result == prior


def test_native_receipt_does_not_mix_different_positions_or_execute_before_entry(paper_data):
    view = View(paper_data, "42", "TON", AT + timedelta(seconds=180))
    receipt = proof(
        paper_data,
        kind="fixed_price_execution_receipt",
        native_price=Decimal(110),
        transaction_succeeded=True,
        offer_or_auction_ruled_out=True,
    )
    later = position(paper_data).model_copy(update={"opened_at": AT + timedelta(seconds=40)})
    assert fill_order(view, buy(paper_data, side="sell"), strategy(), later, (receipt,))[0] is None
