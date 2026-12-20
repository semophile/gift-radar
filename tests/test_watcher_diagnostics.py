from datetime import timedelta

import pytest
from pyrogram.raw import types

from app.adapters.base import SourceUnavailable
from app.adapters.telegram import TelegramAdapter
from app.value_info.diagnostics import failure_metadata
from app.value_info.priority import WatchCandidate, choose
from tests.test_official_evidence import raw_unique, target
from tests.test_value_info import configured


@pytest.mark.parametrize(
    "payload,stage,category",
    [
        (object(), "identity", "unsupported_shape"),
        (raw_unique(id=99), "identity", "identity_unresolved"),
        (raw_unique(attributes=[object()]), "attributes", "unsupported_shape"),
        (
            raw_unique(resell_amount=[types.StarsTonAmount(amount=-1)]),
            "native_asks",
            "malformed_payload",
        ),
    ],
)
def test_rejected_payload_class_has_safe_stage_category(payload, stage, category):
    with pytest.raises(SourceUnavailable) as raised:
        TelegramAdapter(configured())._owner_observation(payload, target())
    detail = failure_metadata(raised.value, owner_succeeded=False, value_succeeded=False)
    assert detail["parser_stage"] == stage and detail["error_category"] == category
    assert not detail["owner_succeeded"] and not detail["value_succeeded"]
    assert "synthetic-private" not in str(detail)


def test_unknown_error_body_is_not_exported_and_partial_owner_is_visible():
    result = failure_metadata(
        SourceUnavailable("secret=private-payload"), owner_succeeded=True, value_succeeded=False
    )
    assert "secret" not in str(result)
    assert result["parser_stage"] == "pre_parser"
    assert result["owner_succeeded"] and result["response_component"] == "value"


def test_lane_diagnostics_do_not_change_fairness():
    from uuid import UUID

    from app.domain import utcnow

    now = utcnow()
    candidates = [
        WatchCandidate(
            target().model_copy(update={"gift_id": UUID(int=i)}),
            90 if i < 3 else 20,
            (),
            None,
            now - timedelta(hours=2) if i == 3 else None,
            ("42",),
        )
        for i in range(1, 5)
    ]
    details = {}
    selected = choose(candidates, 4, quotas=(2, 1, 1), lane_details=details)
    assert [details[q.gift_id]["poll_lane"] for q in selected] == [
        "high",
        "repeat",
        "explore",
        "high",
    ]
    assert len({q.gift_id for q in selected}) == 4


def test_known_private_original_details_are_ignored_without_weakening_unknown_shapes():
    raw = raw_unique()
    raw.gift.attributes.append(
        types.StarGiftAttributeOriginalDetails(
            recipient_id=types.PeerUser(user_id=70003),
            date=123,
        )
    )
    observation = TelegramAdapter(configured())._owner_observation(raw, target())
    assert len(observation.attributes) == 1
    assert "70003" not in observation.model_dump_json()
