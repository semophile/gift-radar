"""Synthetic Getgems ask facts; no live access, sales inference or threshold changes."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import catboost
import pytest

from app.analytics.engine import View
from app.analytics.history import history
from app.analytics.models import ALL_SOURCES, SOURCES, Dataset, Filters, Policy, QuoteFact, ScanFact
from app.learning.features import FEATURE_NAMES, frames
from app.learning.models import VERSION, Frame, LearningPolicy, ModelReport
from app.learning.prediction import forecast

AT = datetime(2026, 10, 12, 12, tzinfo=UTC)
D = Decimal


def dataset(*sources: str) -> Dataset:
    prices = {"portals": D(10), "tonnel": D("10.5"), "telegram": D(11), "getgems": D(8)}
    known_at = AT - timedelta(seconds=60)
    quotes = tuple(
        QuoteFact(
            listing_id=f"{source}-{number}",
            source_listing_id=str(number),
            gift_id=f"gift-{number}",
            collection_id="42",
            number=number,
            source=source,
            currency="TON",
            status="listed",
            price=prices[source] + D(number - 1) * 5,
            observed_at=known_at,
            ingested_at=known_at,
            run_id=f"run-{source}",
            identity_verified=True,
            identity_verified_at=known_at,
        )
        for source in sources
        for number in (1, 2, 3)
    )
    scans = tuple(
        ScanFact(
            collection_id="42",
            source=source,
            currency="TON",
            run_id=f"run-{source}",
            observed_at=known_at,
            ingested_at=known_at,
            complete=True,
        )
        for source in sources
    )
    return Dataset(quotes=quotes, scans=scans)


def floor_history(data: Dataset):
    return history(data, "42", "TON", AT, AT - timedelta(seconds=300), Policy(), Filters())


def test_getgems_best_ask_comparison_and_partial_scan():
    data = dataset(*ALL_SOURCES)
    data = data.model_copy(
        update={
            "scans": tuple(
                scan.model_copy(update={"complete": False}) if scan.source == "getgems" else scan
                for scan in data.scans
            )
        }
    )
    before = data.model_dump_json()
    view = View(data, "42", "TON", AT)
    result = view.current()
    assert view.sources == ALL_SOURCES
    assert result.floor.value == 8
    assert result.listing_count_observed.value == 12
    assert result.market_complete is False
    getgems = next(s for s in result.sources if s.source == "getgems")
    assert getgems.best_ask is not None and getgems.best_ask.number == 1
    assert getgems.floor.value == 8 and getgems.complete is False
    assert "partial_or_unknown_scan" in result.floor.confidence.reasons
    assert result.floor.confidence.factors["source_coverage"] == 1
    spreads = view.comparison().spreads
    assert len(spreads) == 6
    portals_getgems = next(
        s for s in spreads if (s.left_source, s.right_source) == ("portals", "getgems")
    )
    assert portals_getgems.difference.value == -2
    assert portals_getgems.relative_difference.value == D("-.2")
    assert portals_getgems.same_gift
    assert all(m.value is None for m in result.unknown.values())
    assert data.model_dump_json() == before


@pytest.mark.parametrize("fact_kind", ("quotes", "scans"))
@pytest.mark.parametrize("future_clock", ("observed_at", "ingested_at"))
def test_future_getgems_does_not_change_expected_sources_or_confidence(fact_kind, future_clock):
    baseline = dataset(*SOURCES)
    extra = dataset("getgems")
    facts = tuple(
        fact.model_copy(update={future_clock: AT + timedelta(seconds=1)})
        for fact in getattr(extra, fact_kind)
    )
    mixed = baseline.model_copy(update={fact_kind: (*getattr(baseline, fact_kind), *facts)})
    old = View(baseline, "42", "TON", AT)
    current = View(mixed, "42", "TON", AT)
    assert current.sources == SOURCES
    assert current.current().model_dump_json() == old.current().model_dump_json()
    assert current.comparison().model_dump_json() == old.comparison().model_dump_json()
    assert floor_history(mixed).model_dump_json() == floor_history(baseline).model_dump_json()


def test_late_getgems_expiry_does_not_leak_into_history_grid():
    baseline = dataset(*SOURCES)
    extra = (
        dataset("getgems")
        .quotes[0]
        .model_copy(
            update={
                "observed_at": AT - timedelta(seconds=1000),
                "ingested_at": AT + timedelta(seconds=1),
                "identity_verified_at": AT - timedelta(seconds=100),
            }
        )
    )
    mixed = baseline.model_copy(update={"quotes": (*baseline.quotes, extra)})
    assert floor_history(mixed).model_dump_json() == floor_history(baseline).model_dump_json()


@pytest.mark.parametrize("scope", ("collection", "currency"))
def test_getgems_in_other_scope_does_not_change_expected_sources(scope):
    baseline = dataset(*SOURCES)
    updates = {"collection_id": "other"} if scope == "collection" else {"currency": "XTR"}
    extra = dataset("getgems")
    mixed = baseline.model_copy(
        update={
            "quotes": (*baseline.quotes, *(q.model_copy(update=updates) for q in extra.quotes)),
            "scans": (*baseline.scans, *(s.model_copy(update=updates) for s in extra.scans)),
        }
    )
    assert View(mixed, "42", "TON", AT).sources == SOURCES
    assert floor_history(mixed).model_dump_json() == floor_history(baseline).model_dump_json()


def test_known_getgems_empty_scan_penalizes_missing_fresh_source_only_after_availability():
    baseline = dataset(*SOURCES)
    scan = dataset("getgems").scans[0].model_copy(update={"complete": False})
    mixed = baseline.model_copy(update={"scans": (*baseline.scans, scan)})
    current = View(mixed, "42", "TON", AT).current()
    old = View(baseline, "42", "TON", AT).current()
    assert current.sources[-1].status == "no_fresh_listings"
    assert current.floor.value == old.floor.value
    assert current.floor.confidence.factors["source_coverage"] == D(".75")
    assert current.floor.confidence.score == old.floor.confidence.score * D(".75")
    assert "missing_expected_fresh_sources" in current.floor.confidence.reasons


def test_getgems_floor_history_and_stale_exclusion():
    data = dataset(*ALL_SOURCES)
    series = {s.source: s for s in floor_history(data).series}
    assert tuple(series) == (*ALL_SOURCES, "combined")
    assert series["getgems"].points[0].floor.value is None
    assert series["getgems"].points[-1].floor.value == 8
    stale = View(data, "42", "TON", AT + timedelta(seconds=901)).current().sources[-1]
    assert stale.source == "getgems" and stale.status == "stale"
    assert stale.floor.value is None


def test_getgems_learning_features_have_stable_dimensions_and_causal_coverage():
    policy = LearningPolicy()
    assert policy.version == VERSION == "ask-learning-v2-getgems"
    assert len(FEATURE_NAMES) == 18
    assert FEATURE_NAMES[10:14] == (
        "portals_share",
        "tonnel_share",
        "telegram_share",
        "getgems_share",
    )
    assert FEATURE_NAMES[-1] == "getgems_log_relative_ask"
    new, _ = frames(dataset(*ALL_SOURCES), "42", "TON", AT, policy)
    old, _ = frames(dataset(*SOURCES), "42", "TON", AT, policy)
    actual = next(iter(new.values()))
    legacy_sources = next(iter(old.values()))
    assert len(actual.features) == len(legacy_sources.features) == 18
    assert actual.sources == tuple(sorted(ALL_SOURCES))
    assert actual.features[FEATURE_NAMES.index("getgems_share")] == 0.25
    assert actual.features[FEATURE_NAMES.index("getgems_log_relative_ask")] == 0.0
    assert legacy_sources.features[FEATURE_NAMES.index("getgems_share")] == 0.0
    assert legacy_sources.features[FEATURE_NAMES.index("getgems_log_relative_ask")] == -999.0
    assert actual.features[FEATURE_NAMES.index("source_coverage")] == 1.0
    assert legacy_sources.features[FEATURE_NAMES.index("source_coverage")] == 1.0
    future = dataset("getgems")
    mixed = dataset(*SOURCES).model_copy(
        update={
            "quotes": (
                *dataset(*SOURCES).quotes,
                *(
                    q.model_copy(update={"ingested_at": AT + timedelta(seconds=1)})
                    for q in future.quotes
                ),
            ),
            "scans": (
                *dataset(*SOURCES).scans,
                *(
                    s.model_copy(update={"ingested_at": AT + timedelta(seconds=1)})
                    for s in future.scans
                ),
            ),
        }
    )
    assert frames(mixed, "42", "TON", AT, policy)[0] == old


def test_old_serialized_frame_remains_parseable_and_model_is_incompatible(monkeypatch):
    policy = LearningPolicy()
    frame = next(iter(frames(dataset(*SOURCES), "42", "TON", AT, policy)[0].values()))
    old_features = (*frame.features[:13], *frame.features[14:17])
    assert len(old_features) == 16
    legacy_frame = Frame.model_validate(frame.model_dump() | {"features": old_features})
    assert legacy_frame.features == old_features
    report = ModelReport(
        id="old-model",
        version="ask-learning-v1",
        collection_id="42",
        currency="TON",
        horizon_seconds=3600,
        as_of=AT - timedelta(seconds=60),
        status="EXPERIMENTAL",
        dataset_digest="synthetic",
        policy=policy.model_copy(update={"version": "ask-learning-v1"}),
        rows=200,
        independent_ticks=100,
        reasons=(),
        diagnostics={},
        model_json="synthetic-old-model-must-not-load",
        model_sha256="0" * 64,
        library_version=catboost.__version__,
        trained_until=AT - timedelta(seconds=120),
        categories=(frame.cohort.key,),
    )

    def forbidden_load(*args, **kwargs):
        raise AssertionError("old_feature_schema_model_must_not_load")

    monkeypatch.setattr("app.learning.prediction.load", forbidden_load)
    prediction = forecast(frame, 3600, 1, policy, report, report_recorded_at=report.as_of)
    assert prediction.mode == "persistence_baseline"
    assert prediction.version == VERSION and prediction.model_id is None
    assert prediction.median == frame.median
