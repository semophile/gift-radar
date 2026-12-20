"""Matching never relabels selected WATCH as a control or absence as a sale."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.getgems_flow.controls import (
    append_control_outcomes,
    compare_outcomes,
    followup,
    freeze_controls,
    outcome_digest,
)
from app.getgems_flow.metrics import Candidate, Event

T = datetime(2026, 10, 19, tzinfo=UTC)


def candidate(asset, price="10", **changes):
    fields = dict(
        collection="collection",
        asset=asset,
        currency="TON",
        ask=Decimal(price),
        observed_at=T,
        ingested_at=T,
        model="Model",
        backdrop="Backdrop",
    )
    fields.update(changes)
    return Candidate(**fields)


def matched(items, **changes):
    options = dict(
        excluded_assets={"watch"},
        maximum=3,
        stale_seconds=60,
        evidence_by_asset={c.asset: ["evidence-" + c.asset] for c in items},
        metadata_known_at={c.asset: T for c in items},
        selection_reasons={c.asset: ["ASK_DISCOUNT_REJECTED"] for c in items},
    )
    options.update(changes)
    return freeze_controls(candidate("target"), items, T, **options)


def test_nearest_controls_exclude_all_eligible_watch_and_deduplicate():
    items = [
        candidate("far", "20"),
        candidate("near", "11"),
        candidate("watch"),
        candidate("target"),
        candidate("near", "11"),
    ]
    result = matched(items)
    assert [c["source_asset_id"] for c in result] == ["near", "far"]
    assert result[0]["listing_url"] is None
    assert result[0]["source_evidence_ids"] == ["evidence-near"]
    assert result[0]["metadata_known_at"] == T.isoformat()
    assert result[0]["selection_decision"] == "NOT_WATCH"
    assert matched(list(reversed(items))) == result


def test_no_future_stale_other_currency_or_missing_metadata_control():
    items = [
        candidate("future", ingested_at=T + timedelta(seconds=1)),
        candidate("stale", observed_at=T - timedelta(seconds=61)),
        candidate("other", currency="XTR"),
        candidate("missing"),
    ]
    assert matched(items, metadata_known_at={}) == []
    assert (
        matched(items, metadata_known_at={c.asset: T for c in items if c.asset != "missing"}) == []
    )


def test_missing_rationale_or_evidence_fails_closed():
    assert matched([candidate("other")], selection_reasons={}) == []
    assert matched([candidate("other")], evidence_by_asset={}) == []


def event(key, kind="history_sold", *, logical="logical", hours=1, known_hours=1):
    return Event(
        key,
        logical,
        "collection",
        "control",
        kind,
        T + timedelta(hours=hours),
        T + timedelta(hours=known_hours),
        T + timedelta(hours=known_hours),
    )


def frozen():
    return matched([candidate("control")])[0]


def test_absence_is_censored_not_failed_sale_or_profit():
    result = followup(frozen(), (), T + timedelta(hours=6), "6h")
    assert result["status"] == "UNKNOWN_RIGHT_CENSORED"
    assert result["mature"] is True
    assert result["sale_absence_proven"] is False
    assert result["profit"] is None


def test_future_leakage_and_provider_correction():
    rows = (event("sold"), event("correction", "history_cancelSale", known_hours=3))
    early = followup(frozen(), rows, T + timedelta(hours=2), "1h")
    late = followup(frozen(), rows, T + timedelta(hours=4), "1h")
    assert early["provider_sold_evidence_ids"] == ["sold"]
    assert late["provider_sold_evidence_ids"] == []
    assert late["cancel_evidence_ids"] == ["correction"]
    assert early["execution_confirmed"] is False
    assert (
        followup(frozen(), (event("later", hours=2, known_hours=2),), T + timedelta(hours=4), "1h")[
            "status"
        ]
        == "UNKNOWN_RIGHT_CENSORED"
    )


def test_reprice_separate_from_provider_sale():
    result = followup(
        frozen(), (event("price", "history_changePrice"),), T + timedelta(hours=2), "1h"
    )
    assert result["provider_sold_evidence_ids"] == []
    assert result["listing_or_reprice_evidence_ids"] == ["price"]


def test_matched_comparison_uses_mature_hits_with_explicit_censored_denominator():
    selected = followup(frozen(), (), T + timedelta(hours=2), "1h")
    selected.update(group="selected", pair_key="decision", source_asset_id="selected")
    control = followup(frozen(), (event("sale"),), T + timedelta(hours=2), "1h")
    control.update(group="control", pair_key="decision")
    immature = {**control, "mature": False, "pair_key": "immature"}
    compared = compare_outcomes([selected, control, immature, control])
    assert compared["paired_groups"] == 1
    assert compared["unpaired_groups"] == 0
    pair = compared["pairs"][0]
    assert pair["selected"]["observed_provider_sold_hits"] == 0
    assert pair["selected"]["sale_outcome_unknown_or_right_censored"] == 1
    assert pair["selected"]["negative_labels"] == 0
    assert pair["controls"]["observed_hit_lower_bound"] == "1"
    assert pair["controls"]["certified_no_sale"] == 0
    assert compared["coverage_complete"] is False
    assert compared["edge_established"] is False


def test_unpaired_or_different_cutoff_is_never_complete_comparison():
    row = followup(frozen(), (), T + timedelta(hours=2), "1h")
    row.update(group="selected", pair_key="decision")
    other = {
        **row,
        "group": "control",
        "source_asset_id": "other",
        "knowledge_cutoff": (T + timedelta(seconds=1)).isoformat(),
    }
    compared = compare_outcomes([row, other])
    assert compared["paired_groups"] == 0
    assert compared["unpaired_groups"] == 2


async def test_followup_cannot_invent_missing_selected_target_or_future_decision():
    decision = SimpleNamespace(observed_at=T, ingested_at=T, payload={"controls": [frozen()]})
    assert await append_control_outcomes(None, decision, T + timedelta(hours=2)) == 0
    decision.observed_at = T + timedelta(hours=3)
    assert await append_control_outcomes(None, decision, T + timedelta(hours=2)) == 0


def test_outcome_digest_ignores_poll_clock_but_versions_late_evidence_and_price_corrections():
    before = followup(frozen(), (), T + timedelta(hours=2), "1h")
    poll = followup(frozen(), (), T + timedelta(hours=3), "1h")
    assert outcome_digest(before) == outcome_digest(poll)
    after = followup(frozen(), (event("late", known_hours=3),), T + timedelta(hours=4), "1h")
    assert outcome_digest(after) != outcome_digest(before)
    corrected = {**after, "provider_sale_prices": [{"price": "11", "currency": "TON"}]}
    assert outcome_digest(corrected) != outcome_digest(after)
    old_selected = {**before, "group": "selected", "pair_key": "decision"}
    new_selected = {**after, "group": "selected", "pair_key": "decision"}
    control = {**poll, "group": "control", "pair_key": "decision", "source_asset_id": "other"}
    compared = compare_outcomes([new_selected, control, old_selected])
    assert compared["pairs"][0]["selected"]["observed_provider_sold_hits"] == 1
    assert old_selected["status"] == "UNKNOWN_RIGHT_CENSORED"


def test_unavailable_controls_are_unknown_coverage_not_matched_negative():
    from app.getgems_flow.controls import research_coverage

    selected = followup(frozen(), (), T + timedelta(hours=2), "1h")
    selected.update(group="selected", pair_key="decision", control_status="UNAVAILABLE")
    result = compare_outcomes([selected])
    assert result["pairs"] == []
    assert result["unpaired_signal_outcomes"][0]["selected"]["negative_labels"] == 0
    assert result["unpaired_signal_outcomes"][0]["included_in_matched_comparison"] is False
    coverage = research_coverage(
        [
            {
                "id": "a",
                "opportunity": {"decision": "WATCH"},
                "controls": [],
                "control_status": "UNAVAILABLE",
            }
        ]
    )
    assert coverage["signals_total"] == coverage["signals_without_controls"] == 1
    assert coverage["signals_with_controls"] == 0
    assert coverage["control_match_rate"] == "0"
