"""Deterministic chronological paper state machine. Exits never read ahead."""

import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from app.analytics.engine import View, price
from app.analytics.models import (
    ALL_SOURCES,
    AnalyticsCapacityError,
    Currency,
    Dataset,
    available_at,
)
from app.simulation.confirmed import ConfirmedPaperEvidence
from app.simulation.fills import fill_order
from app.simulation.metrics import metrics
from app.simulation.models import (
    BacktestResult,
    EquityPoint,
    Order,
    Position,
    SignalEvent,
    Strategy,
    Trade,
)
from app.simulation.signals import generate, identity_conflicts

D = Decimal


def identifier(*parts) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps(parts, sort_keys=True, default=str)))


def clipped(data: Dataset, collection_id: str, currency: Currency, end: datetime) -> Dataset:
    quotes = [
        q
        for q in data.quotes
        if q.collection_id == collection_id
        and q.currency == currency
        and q.source in ALL_SOURCES
        and available_at(q.observed_at, q.ingested_at) <= end
    ]
    quotes = [
        q.model_copy(update={"identity_verified": False, "identity_verified_at": None})
        if q.identity_verified_at is not None and q.identity_verified_at > end
        else q
        for q in quotes
    ]
    gift_ids = {q.gift_id for q in quotes}
    attrs = [
        a
        for a in data.attributes
        if a.gift_id in gift_ids and available_at(a.observed_at, a.ingested_at) <= end
    ]
    scans = [
        s
        for s in data.scans
        if s.collection_id == collection_id
        and s.currency in (currency, "NONE")
        and available_at(s.observed_at, s.ingested_at) <= end
    ]
    return Dataset(
        quotes=tuple(sorted(quotes, key=lambda q: (q.listing_id, q.observed_at, q.ingested_at))),
        attributes=tuple(
            sorted(attrs, key=lambda a: (a.gift_id, a.source, a.kind, a.observed_at, a.ingested_at))
        ),
        scans=tuple(
            sorted(
                scans, key=lambda s: (s.source, s.observed_at, s.ingested_at, s.currency, s.run_id)
            )
        ),
    )


def run_backtest(
    data: Dataset,
    collection_id: str,
    currency: Currency,
    start: datetime,
    end: datetime,
    strategy: Strategy | None = None,
    confirmed_evidence: tuple[ConfirmedPaperEvidence, ...] = (),
) -> BacktestResult:
    strategy = strategy or Strategy()
    if any(t.tzinfo is None or t.utcoffset() is None for t in (start, end)):
        raise ValueError("aware_simulation_range_required")
    if start > end or end - start > timedelta(days=31):
        raise ValueError("simulation_range_must_be_within_31_days")
    count = int((end - start).total_seconds()) // strategy.step_seconds + 1
    if count + int((end - start).total_seconds() % strategy.step_seconds != 0) > strategy.max_ticks:
        raise AnalyticsCapacityError("simulation_tick_capacity_exceeded")
    data = clipped(data, collection_id, currency, end)
    work = count * (
        len(data.quotes)
        + len(data.attributes)
        + len(data.scans)
        + min(len(data.quotes), strategy.analytics.max_anomaly_candidates) * len(data.quotes)
    )
    if work > 15_000_000:
        raise AnalyticsCapacityError("simulation_work_capacity_exceeded")
    digest = hashlib.sha256(data.model_dump_json().encode()).hexdigest()
    known_evidence = sorted(
        (
            proof.model_dump(mode="json")
            for proof in confirmed_evidence
            if available_at(proof.observed_at, proof.ingested_at) <= end
        ),
        key=lambda proof: proof["id"],
    )
    if known_evidence:
        digest = hashlib.sha256(
            (digest + json.dumps(known_evidence, sort_keys=True)).encode()
        ).hexdigest()
    run_id = identifier(
        strategy.version,
        collection_id,
        currency,
        start,
        end,
        strategy.model_dump(mode="json"),
        digest,
    )
    ticks = [start + timedelta(seconds=i * strategy.step_seconds) for i in range(count)]
    if ticks[-1] != end:
        ticks.append(end)
    cash = strategy.initial_cash
    signals: list[SignalEvent] = []
    orders: dict[str, Order] = {}
    positions: dict[str, Position] = {}
    trades: list[Trade] = []
    equity = [
        EquityPoint(at=start, cash_gross=cash, marked_equity_ask_proxy=cash, unmarked_positions=0)
    ]
    entered_gifts: set[str] = set()
    truncated = False
    entry_rejections: Counter[str] = Counter()
    fill_rejections: Counter[str] = Counter()

    def hypothetical_fee(value: Decimal) -> Decimal | None:
        if strategy.hypothetical_fee_bps is None and strategy.hypothetical_flat_fee is None:
            return None
        return value * (strategy.hypothetical_fee_bps or D(0)) / 10000 + (
            strategy.hypothetical_flat_fee or D(0)
        )

    for at in ticks:
        view = View(data, collection_id, currency, at, strategy.analytics)
        for order in sorted(orders.values(), key=lambda o: (o.side != "sell", o.created_at, o.id)):
            if order.state != "pending":
                continue
            position = positions.get(order.position_id or "")
            fill, reason = fill_order(view, order, strategy, position, confirmed_evidence)
            if fill is None:
                fill_rejections[reason] += 1
                orders[order.id] = order.model_copy(
                    update={
                        "state": "expired" if at > order.expires_at else "pending",
                        "reason": reason,
                    }
                )
                continue
            if order.side == "buy":
                if fill.price > cash or fill.price > strategy.max_entry_notional:
                    orders[order.id] = order.model_copy(
                        update={"state": "rejected", "reason": "simulation_budget_exceeded"}
                    )
                    continue
                cash -= fill.price
                position_id = identifier("position", order.id, at)
                position = Position(
                    id=position_id,
                    order_id=order.id,
                    signal_id=order.signal_id,
                    gift_id=order.gift_id,
                    number=order.number,
                    listing_id=order.listing_id,
                    source=order.source,
                    currency=currency,
                    opened_at=at,
                    entry_price=fill.price,
                    hypothetical_fees=hypothetical_fee(fill.price),
                )
                positions[position_id] = position
                entered_gifts.add(order.gift_id)
            else:
                if position is None or position.state != "open":
                    raise ValueError("open_position_required_for_simulated_exit")
                cash += fill.price
                pnl = fill.price - position.entry_price
                fee = hypothetical_fee(fill.price)
                total_fee = None if fee is None else fee + (position.hypothetical_fees or D(0))
                positions[position.id] = position.model_copy(
                    update={
                        "state": "closed",
                        "closed_at": at,
                        "exit_price": fill.price,
                        "gross_realized_pnl_proxy": pnl,
                        "gross_unrealized_pnl_proxy": D(0),
                        "hypothetical_fees": total_fee,
                        "hypothetical_net_pnl": pnl - total_fee if total_fee is not None else None,
                        "pnl_classification": "EVIDENCE_BACKED_SIMULATED"
                        if strategy.fill_mode == "confirmed-evidence-only"
                        else "MARK_TO_MODEL",
                        "time_in_position_seconds": D(
                            str((at - position.opened_at).total_seconds())
                        ),
                    }
                )
            if position is None:
                raise ValueError("simulated_position_required")
            orders[order.id] = order.model_copy(
                update={
                    "state": "filled",
                    "filled_at": at,
                    "reason": reason,
                    "position_id": position.id,
                }
            )
            trades.append(
                Trade(
                    id=identifier("trade", order.id, at),
                    position_id=position.id,
                    order_id=order.id,
                    signal_id=order.signal_id,
                    source=order.source,
                    gift_id=order.gift_id,
                    currency=currency,
                    side=order.side,
                    timestamp=at,
                    price=fill.price,
                    hypothetical_fees=hypothetical_fee(fill.price),
                    fill=fill,
                )
            )

        conflicts = identity_conflicts(view)
        for position in list(positions.values()):
            if position.state != "open":
                continue
            quote = next(
                (
                    q
                    for q in view.fresh
                    if q.listing_id == position.listing_id
                    and q.source == position.source
                    and q.gift_id == position.gift_id
                    and q.number == position.number
                    and view.verified(q)
                    and q.gift_id not in conflicts
                    and q.listing_id not in view.outlier_ids
                ),
                None,
            )
            mark = price(quote) if quote else None
            positions[position.id] = position.model_copy(
                update={
                    "mark_at": quote.observed_at if quote else None,
                    "mark_ask_proxy": mark,
                    "gross_unrealized_pnl_proxy": mark - position.entry_price
                    if mark is not None
                    else None,
                    "time_in_position_seconds": D(str((at - position.opened_at).total_seconds())),
                }
            )
            pending_exit = any(
                o.side == "sell" and o.position_id == position.id and o.state == "pending"
                for o in orders.values()
            )
            if pending_exit or quote is None or quote.observed_at <= position.opened_at:
                continue
            change = (price(quote) - position.entry_price) / position.entry_price
            exit_reason = (
                "take_profit_ask_proxy"
                if change >= strategy.take_profit_fraction
                else "stop_loss_ask_proxy"
                if change <= -strategy.stop_loss_fraction
                else "max_holding_time"
                if (at - position.opened_at).total_seconds() >= strategy.max_hold_seconds
                else None
            )
            if exit_reason:
                oid = identifier("sell-intent", position.id, at)
                orders[oid] = Order(
                    id=oid,
                    signal_id=position.signal_id,
                    listing_id=quote.listing_id,
                    source_listing_id=quote.source_listing_id,
                    gift_id=position.gift_id,
                    number=position.number,
                    source=position.source,
                    side="sell",
                    created_at=at,
                    expires_at=at + timedelta(seconds=strategy.order_timeout_seconds),
                    limit_ask=price(quote),
                    reason=exit_reason,
                    trigger_reason=exit_reason,
                    position_id=position.id,
                    fill_mode=strategy.fill_mode,
                )

        batch = generate(view, strategy.signals)
        truncated |= batch.candidates_truncated
        signals.extend(batch.items)
        if len(signals) > strategy.max_signals:
            raise AnalyticsCapacityError("simulation_signal_capacity_exceeded")
        ranked = sorted(
            (
                s
                for s in batch.items
                if s.kind == "potentially_underpriced"
                and s.opportunity_score is not None
                and s.opportunity_score.value is not None
            ),
            key=lambda s: (
                -(s.opportunity_score.value or D(0)) if s.opportunity_score is not None else D(0),
                s.id,
            ),
        )
        for signal in ranked:
            rank = signal.opportunity_score
            if (
                rank is None
                or rank.value is None
                or rank.value < strategy.minimum_opportunity_score
            ):
                entry_rejections["opportunity_score_below_threshold"] += 1
                continue
            if (
                signal.listing_id is None
                or signal.gift_id is None
                or signal.number is None
                or signal.source_listing_id is None
            ):
                entry_rejections["invalid_public_identity"] += 1
                continue
            if signal.gift_id in entered_gifts:
                entry_rejections["gift_already_entered"] += 1
                continue
            pending = [o for o in orders.values() if o.side == "buy" and o.state == "pending"]
            if any(o.gift_id == signal.gift_id for o in pending):
                entry_rejections["gift_already_pending"] += 1
                continue
            open_count = sum(p.state == "open" for p in positions.values())
            if open_count + len(pending) >= strategy.max_positions:
                entry_rejections["position_capacity"] += 1
                continue
            quote = next(q for q in view.fresh if q.listing_id == signal.listing_id)
            reserve_factor = (
                D(1) + strategy.conservative_price_haircut_bps / 10000
                if strategy.fill_mode == "conservative"
                else D(1)
            )
            cost = price(quote) * reserve_factor
            reserved = sum((o.limit_ask * reserve_factor for o in pending), D(0))
            if price(quote) <= 0:
                entry_rejections["nonpositive_ask"] += 1
                continue
            if cost > strategy.max_entry_notional:
                entry_rejections["entry_notional_limit"] += 1
                continue
            if cost > cash - reserved:
                entry_rejections["cash_or_reserved_budget"] += 1
                continue
            oid = identifier("buy-intent", signal.id, strategy.model_dump(mode="json"))
            orders[oid] = Order(
                id=oid,
                signal_id=signal.id,
                listing_id=signal.listing_id,
                source_listing_id=signal.source_listing_id,
                gift_id=signal.gift_id,
                number=signal.number,
                source=signal.source,
                side="buy",
                created_at=at,
                expires_at=at + timedelta(seconds=strategy.order_timeout_seconds),
                limit_ask=price(quote),
                reason="awaiting_fill_model_confirmation",
                fill_mode=strategy.fill_mode,
            )
        opened = [p for p in positions.values() if p.state == "open"]
        unmarked = sum(p.mark_ask_proxy is None for p in opened)
        marked_value = sum((p.mark_ask_proxy or D(0) for p in opened), D(0))
        equity.append(
            EquityPoint(
                at=at,
                cash_gross=cash,
                marked_equity_ask_proxy=cash + marked_value if unmarked == 0 else None,
                unmarked_positions=unmarked,
            )
        )

    position_list = sorted(positions.values(), key=lambda p: (p.opened_at, p.id))
    return BacktestResult(
        id=run_id,
        version=strategy.version,
        collection_id=collection_id,
        currency=currency,
        start=start,
        end=end,
        strategy=strategy,
        dataset_digest=digest,
        signals=tuple(signals),
        orders=tuple(sorted(orders.values(), key=lambda o: (o.created_at, o.id))),
        positions=tuple(position_list),
        trades=tuple(trades),
        equity=tuple(equity),
        metrics=metrics(currency, strategy, signals, position_list, trades, equity),
        candidate_scans_truncated=truncated,
        pnl_classification="EVIDENCE_BACKED_SIMULATED"
        if strategy.fill_mode == "confirmed-evidence-only"
        and any(p.state == "closed" for p in position_list)
        else "MARK_TO_MODEL",
        entry_rejections=dict(entry_rejections),
        fill_attempt_rejections=dict(fill_rejections),
        limitations=(
            "simulation_not_real_execution",
            "asks_not_sales_or_executable_bids",
            "partial_market_coverage",
            "no_ownership_or_market_impact_model",
            "unknown_real_fees_fx_and_transfer_costs",
            "closed_fill_cohort_precision_proxy_selection_bias",
            "missing_marks_make_total_pnl_and_drawdown_unavailable",
            "no_forced_liquidation_at_end",
            "one_entry_per_gift_per_run",
        ),
    )
