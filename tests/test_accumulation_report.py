from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.accumulation_report import (
    Window,
    code_counts,
    cutoff_for,
    point_diagnostics,
    research_summary,
    run_gaps,
    safe_code,
)
from app.analytics.models import Dataset
from app.simulation.models import Strategy

AT = datetime(2026, 10, 12, tzinfo=UTC)


def window():
    return Window(start_at=AT, end_at=AT + timedelta(hours=72))


def test_window_never_uses_future_or_unfinished_final_result():
    value = window()
    assert cutoff_for(value, AT + timedelta(hours=3)) == AT + timedelta(hours=3)
    assert cutoff_for(value, AT + timedelta(hours=74)) == value.end_at
    with pytest.raises(ValueError, match="not_started"):
        cutoff_for(value, AT - timedelta(seconds=1))
    with pytest.raises(ValueError, match="aware"):
        cutoff_for(value, datetime(2026, 10, 12))


def test_window_requires_aware_chronology_and_bounds():
    for arguments in (
        {"start_at": AT, "end_at": AT},
        {"start_at": AT, "end_at": AT + timedelta(days=8)},
        {"start_at": "2026-10-12T00:00:00", "end_at": AT + timedelta(days=3)},
        {"start_at": AT, "end_at": AT + timedelta(days=3), "sources": ("invented",)},
    ):
        with pytest.raises(ValidationError):
            Window(**arguments)


def test_gaps_include_missing_source_and_trailing_gap_without_outage_claim():
    at = AT + timedelta(seconds=1500)
    missing = run_gaps([], AT, at, 300)
    assert missing["missing_source"] and missing["last_run_age_seconds"] is None
    assert missing["long_gap_count"] == 1
    dates = [AT, AT + timedelta(seconds=300), AT + timedelta(seconds=600)]
    result = run_gaps(dates, AT, at, 300)
    assert result["long_gap_count"] == 1
    assert result["maximum_observed_gap_seconds"] == 900
    assert "not_proof_of_market_unavailability" in result["basis"]


def test_gap_calculation_excludes_future_dates_and_is_deterministic():
    dates = [AT + timedelta(seconds=300), AT, AT + timedelta(hours=8), AT]
    left = run_gaps(dates, AT, AT + timedelta(seconds=600), 300)
    right = run_gaps(list(reversed(dates)), AT, AT + timedelta(seconds=600), 300)
    assert left == right
    assert left["long_gap_count"] == 0 and left["last_run_age_seconds"] == 300


def test_only_safe_aggregate_fields_leave_research_artifact():
    row = dict(
        id="synthetic",
        collection_id="42",
        currency="TON",
        start=AT - timedelta(hours=2),
        end=AT - timedelta(hours=1),
        created_at=AT,
        history_sufficient=False,
        summary={
            "signals": "sensitive-value",
            "intents": 0,
            "hypothetical_fills": 0,
            "exits": 0,
            "diagnostics": {
                "funnel": {"candidates": 5},
                "first_rejections": {"discount_below_threshold": 5},
                "score_rejection_examples": [{"seller": "private"}],
            },
            "model_json": "secret-model",
            "seller": "private",
        },
    )
    result = research_summary(row, window())
    assert result["signals"] is None and result["precedes_collection_window"]
    assert result["first_rejections"] == {"discount_below_threshold": 5}
    assert "private" not in str(result) and "secret-model" not in str(result)
    assert safe_code("authorization: private") == "unknown"
    assert code_counts({"safe_reason": 2, "unsafe reason": 3, "bad": -1, "boolean": True}) == {
        "safe_reason": 2,
        "unknown": 3,
    }


def test_optional_current_diagnostics_is_one_tick_without_policy_or_history_mutation():
    data = Dataset.model_validate_json(
        Path("tests/fixtures/research-observations.json").read_text()
    )
    at = min(quote.observed_at for quote in data.quotes)
    strategy = Strategy()
    before_data, before_strategy = data.model_dump_json(), strategy.model_dump_json()
    result = point_diagnostics(data, "42", "TON", at, strategy)
    assert result["basis"] == "one_current_asof_tick_not_72h_strategy_performance"
    assert result["intents"] is None and result["hypothetical_fills"] is None
    assert not {"intents", "hypothetical_fills", "exits"} & result["analytic_gates_funnel"].keys()
    assert result == point_diagnostics(data, "42", "TON", at, strategy)
    assert data.model_dump_json() == before_data and strategy.model_dump_json() == before_strategy
    # Quotes observed later and quotes ingested later cannot alter the point-time result.
    future = data.model_copy(
        update={
            "quotes": tuple(
                quote.model_copy(update={"price": quote.price * 1000})
                if quote.observed_at > at or quote.ingested_at > at
                else quote
                for quote in data.quotes
            )
        }
    )
    assert point_diagnostics(future, "42", "TON", at, strategy) == result
