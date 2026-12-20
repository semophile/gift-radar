from decimal import Decimal
from statistics import median

from app.analytics.engine import measured, unknown
from app.analytics.models import Confidence, Currency, Metric
from app.simulation.models import EquityPoint, Position, SignalEvent, Strategy, Trade

D = Decimal


def metrics(
    currency: Currency,
    strategy: Strategy,
    signals: list[SignalEvent],
    positions: list[Position],
    trades: list[Trade],
    equity: list[EquityPoint],
) -> dict[str, Metric]:
    quality = Confidence(
        score=D("0.25"),
        reasons=("hypothetical_fills", "asks_not_sales", "uncalibrated_simulation_quality"),
    )

    def metric(value, unit="count", basis="simulation_counter"):
        return measured(value, unit, basis, quality)

    closed = [p for p in positions if p.state == "closed"]
    opened = [p for p in positions if p.state == "open"]
    realized = sum((p.gross_realized_pnl_proxy or D(0) for p in closed), D(0))
    marks_known = all(p.gross_unrealized_pnl_proxy is not None for p in opened)
    unrealized = sum((p.gross_unrealized_pnl_proxy or D(0) for p in opened), D(0))
    returns = [
        (p.exit_price - p.entry_price) / p.entry_price
        for p in closed
        if p.exit_price is not None and p.entry_price > 0
    ]
    wins = sum(
        1
        for p in closed
        if p.gross_realized_pnl_proxy is not None and p.gross_realized_pnl_proxy > 0
    )
    losses = sum(
        1
        for p in closed
        if p.gross_realized_pnl_proxy is not None and p.gross_realized_pnl_proxy < 0
    )
    opportunities = {s.id for s in signals if s.kind == "potentially_underpriced"}
    evaluated = {p.signal_id for p in closed}
    drawdown = unknown("fraction", "unmarked_equity_path", "gross_ask_equity_drawdown_proxy")
    drawdown_amount = unknown(currency, "unmarked_equity_path", "gross_ask_equity_drawdown_proxy")
    if equity and all(e.marked_equity_ask_proxy is not None for e in equity):
        peak, max_fraction, max_amount = strategy.initial_cash, D(0), D(0)
        for e in equity:
            value = e.marked_equity_ask_proxy
            if value is None:
                raise ValueError("equity_unavailable")
            peak = max(peak, value)
            max_amount = max(max_amount, peak - value)
            if peak > 0:
                max_fraction = max(max_fraction, (peak - value) / peak)
        drawdown = metric(max_fraction, "fraction", "gross_ask_equity_drawdown_proxy")
        drawdown_amount = metric(max_amount, currency, "gross_ask_equity_drawdown_proxy")
    has_fee_assumption = (
        strategy.hypothetical_fee_bps is not None or strategy.hypothetical_flat_fee is not None
    )
    hypothetical = sum((p.hypothetical_net_pnl or D(0) for p in closed), D(0))
    return {
        "number_of_signals": metric(len(signals)),
        "simulated_entries": metric(sum(t.side == "buy" for t in trades)),
        "simulated_exits": metric(sum(t.side == "sell" for t in trades)),
        "open_positions": metric(len(opened)),
        "gross_realized_pnl": metric(realized, currency, "simulated_closed_ask_proxy_pnl"),
        "gross_unrealized_pnl": metric(unrealized, currency, "open_ask_mark_proxy")
        if marks_known
        else unknown(currency, "missing_stale_or_suspicious_mark"),
        "gross_pnl": metric(realized + unrealized, currency, "simulated_ask_proxy_pnl")
        if marks_known
        else unknown(currency, "missing_stale_or_suspicious_mark"),
        "win_count": metric(wins),
        "loss_count": metric(losses),
        "breakeven_count": metric(len(closed) - wins - losses),
        "max_drawdown": drawdown,
        "max_drawdown_amount": drawdown_amount,
        "median_return": metric(median(returns), "fraction", "closed_ask_return_proxy")
        if returns
        else unknown("fraction", "no_simulated_exits"),
        "median_time_in_position": metric(
            median([p.time_in_position_seconds for p in closed]),
            "seconds",
            "closed_simulated_holding_time",
        )
        if closed
        else unknown("seconds", "no_simulated_exits"),
        "signal_precision_proxy": metric(
            D(wins) / len(closed),
            "fraction",
            "positive_ask_return_among_closed_simulated_entries_proxy",
        )
        if closed
        else unknown("fraction", "no_evaluable_simulated_outcomes"),
        "evaluated_opportunity_signals": metric(len(evaluated)),
        "unevaluated_opportunity_signals": metric(len(opportunities - evaluated)),
        "hypothetical_net_pnl": metric(
            hypothetical, currency, "hypothetical_fee_scenario_closed_pnl"
        )
        if has_fee_assumption
        else unknown(currency, "no_hypothetical_fee_assumption"),
        "real_net_profit": unknown(currency, "no_confirmed_execution_or_fees"),
    }
