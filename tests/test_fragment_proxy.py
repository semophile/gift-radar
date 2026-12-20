"""Source-native proxy targets require actual future quotes, never disappearance."""

import math
from datetime import timedelta
from types import SimpleNamespace

from app.learning.fragment_proxy import audit, pairs, parse
from app.learning.models import LearningPolicy
from tests.test_sales import AT


def test_real_request_latency_conflicts_and_extreme_ratios():
    row = observation(AT)
    row.observed_at = AT + timedelta(seconds=3)
    row.ingested_at = AT + timedelta(seconds=4)
    quotes, rejected = parse([row], AT + timedelta(seconds=5))
    assert len(quotes) == 1 and not rejected
    replay = observation(AT, ingested=AT + timedelta(seconds=10))
    assert parse([row, replay], AT + timedelta(seconds=11))[0][0].ingested_at == row.ingested_at
    assert not parse([row, observation(AT, "6")], AT + timedelta(seconds=5))[0]
    extreme, _ = parse(
        [observation(AT, "1e-300"), observation(AT + timedelta(hours=1), "1e300")],
        AT + timedelta(hours=2),
    )
    assert math.isfinite(pairs(extreme, 3600)[0][0].label)


def observation(at, price="5", subject="/gift/lunarsnake-5364", ingested=None, currency="TON"):
    return SimpleNamespace(
        source="fragment",
        kind="fragment_research_observation",
        observed_at=at,
        ingested_at=ingested or at,
        details={
            "source_quote_proxies": [
                {
                    "source_subject": subject,
                    "reported_ask_proxy": str(price),
                    "currency": currency,
                    "status": "For sale",
                    "observed_at": at.isoformat(),
                }
            ]
        },
    )


def test_both_clocks_cutoff_currency_identity_and_no_disappearance_labels():
    rows = [
        observation(AT),
        observation(AT + timedelta(hours=1), "6"),
        observation(AT, "20", ingested=AT + timedelta(days=1)),
        observation(AT, currency="RUB"),
        observation(AT, subject="https://evil.example/gift/a-1"),
    ]
    quotes, rejects = parse(rows, AT + timedelta(hours=2))
    assert len(quotes) == 2
    assert rejects["future_knowledge"] == 1 and rejects["invalid_quote"] == 2
    examples, rejected = pairs(quotes, 3600)
    assert len(examples) == 1
    assert examples[0].future.price == 6
    assert rejected["missing_future_observation_not_sale"] == 1
    report = audit(rows, AT + timedelta(hours=2))
    assert report["identity_verified"] is False
    assert report["sale_probability"] is None and report["predictions"] == []
    assert report["status"] == "INSUFFICIENT_HISTORY"
    assert not any(h["training_triggered"] for h in report["horizons"])


def test_stale_features_and_missing_future_are_not_valid_labels():
    quotes, _ = parse(
        [
            observation(AT, ingested=AT + timedelta(hours=3)),
            observation(AT + timedelta(hours=24), "6"),
        ],
        AT + timedelta(days=2),
    )
    examples, rejected = pairs(quotes, 3600)
    assert not examples and rejected["stale_feature"] == 1
    quotes, _ = parse(
        [observation(AT), observation(AT + timedelta(hours=12), "6")], AT + timedelta(days=2)
    )
    assert pairs(quotes, 3600)[1]["stale_target"] == 1


def test_synthetic_full_gates_actual_cpu_fit_and_deterministic_holdout():
    # 30 days of independent hourly ticks pass unchanged 7d / 2d / 2d gates.
    rows = [observation(AT + timedelta(hours=i), 5 + i / 100) for i in range(720)]
    policy = LearningPolicy(horizons=(3600,), iterations=10)
    first = audit(rows, AT + timedelta(hours=720), policy)
    second = audit(rows, AT + timedelta(hours=720), policy)
    assert first == second
    horizon = first["horizons"][0]
    assert horizon["training_triggered"] is True
    assert all(f["sufficient"] for f in horizon["folds"])
    assert horizon["persistence_baseline_mae_log"] > 0
    assert horizon["model_deployed"] is False
    assert first["predictions"] == []


def test_repeated_same_tick_cannot_replace_independent_history():
    rows = [observation(AT, subject=f"/gift/lunarsnake-{i + 1}") for i in range(300)]
    report = audit(rows, AT + timedelta(days=30))
    assert report["status"] == "INSUFFICIENT_HISTORY"
    assert all(h["paired_rows"] == 0 for h in report["horizons"])
