"""Identity conflict checks, with synthetic raw objects and sanitized real evidence."""

import copy
import json
from pathlib import Path

import pytest
from pyrogram.raw import types

from app.adapters.mapping_smoke import (
    public_telegram_identity,
    tonnel_query_slug,
    verify_portals,
    verify_tonnel,
)


def gift():
    rarity = types.StarGiftAttributeRarity(permille=10)
    return types.StarGiftUnique(
        id=99, gift_id=42, title="Synthetic Gift", slug="OfficialPrefix-7", num=7,
        availability_issued=1, availability_total=10, owner_name="PRIVATE_SYNTHETIC_OWNER",
        attributes=[
            types.StarGiftAttributeModel(
                name="Synthetic Model", document=types.DocumentEmpty(id=1), rarity=rarity,
            ),
            types.StarGiftAttributePattern(
                name="Synthetic Symbol", document=types.DocumentEmpty(id=2), rarity=rarity,
            ),
            types.StarGiftAttributeBackdrop(
                name="Synthetic Blue", backdrop_id=3, center_color=0, edge_color=0,
                pattern_color=0, text_color=0, rarity=rarity,
            ),
        ],
    )


def portals():
    return {
        "id": "00000000-0000-4000-8000-000000000001",
        "collection_id": "00000000-0000-4000-8000-000000000002",
        "tg_id": "OfficialPrefix-7", "external_collection_number": 7,
        "name": "Synthetic Gift", "status": "listed", "price": "1",
        "attributes": [
            {"type": "model", "value": "Synthetic Model"},
            {"type": "symbol", "value": "Synthetic Symbol"},
            {"type": "backdrop", "value": "Synthetic Blue"},
        ],
        "owner": {"name": "PRIVATE_SYNTHETIC_OWNER"},
    }


def tonnel():
    return {
        "gift_id": 9001, "gift_num": 7, "name": "Synthetic Gift",
        "asset": "TON", "status": "forsale", "price": "1.123456789",
        "model": "Synthetic Model (1%)", "symbol": "Synthetic Symbol (0.2%)",
        "backdrop": "Synthetic Blue (1.5%)", "seller": "PRIVATE_SYNTHETIC_OWNER",
    }


def test_identity_evidence_drops_owners_and_distinguishes_all_identifiers():
    proof = verify_portals(portals(), gift())
    assert proof["source_gift_id"] == portals()["id"]
    assert proof["telegram"]["base_gift_id"] == "42"
    assert proof["telegram"]["unique_gift_id"] == "99"
    assert proof["telegram"]["number"] == 7
    assert "PRIVATE_SYNTHETIC_OWNER" not in json.dumps(proof)
    assert set(proof["telegram"]["attributes"]) == {"model", "symbol", "backdrop"}


@pytest.mark.parametrize("field,value", [
    ("tg_id", "WrongPrefix-7"), ("external_collection_number", 8),
    ("name", "Different Gift"), ("tg_id", "https://example.invalid/7"),
])
def test_portals_explicit_slug_serial_and_title_conflicts_are_rejected(field, value):
    row = portals()
    row[field] = value
    with pytest.raises(ValueError):
        verify_portals(row, gift())


@pytest.mark.parametrize("index", [0, 1, 2])
def test_every_portals_attribute_must_match(index):
    row = portals()
    row["attributes"][index]["value"] = "Wrong Attribute"
    with pytest.raises(ValueError):
        verify_portals(row, gift())


def test_tonnel_slug_uses_authenticated_anchor_prefix_instead_of_display_name():
    anchor = verify_portals(portals(), gift())
    assert tonnel_query_slug(tonnel(), anchor) == "OfficialPrefix-7"
    proof = verify_tonnel(tonnel(), gift(), anchor)
    assert proof["source_gift_id"] == "9001"
    assert proof["source_collection_id"] == "telegram-base:42"
    assert proof["source_collection_id_basis"] == "configured_query_route_not_provider_native_id"
    assert "PRIVATE_SYNTHETIC_OWNER" not in json.dumps(proof)


@pytest.mark.parametrize("field,value", [
    ("gift_num", 8), ("name", "Different Gift"), ("model", "Wrong Model (1%)"),
    ("symbol", "Wrong Symbol"), ("backdrop", "Wrong Blue"),
])
def test_tonnel_serial_title_or_attribute_conflict_is_rejected(field, value):
    row = tonnel()
    row[field] = value
    with pytest.raises(ValueError):
        verify_tonnel(row, gift(), verify_portals(portals(), gift()))


def test_tonnel_base_id_conflict_cannot_reassign_the_anchor():
    anchor = verify_portals(portals(), gift())
    other = gift()
    other.gift_id = 43
    with pytest.raises(ValueError):
        verify_tonnel(tonnel(), other, anchor)


def test_incomplete_or_duplicate_official_attributes_fail_closed():
    obj = gift()
    obj.attributes.pop()
    with pytest.raises(ValueError):
        public_telegram_identity(obj)
    obj.attributes.append(copy.copy(obj.attributes[0]))
    with pytest.raises(ValueError):
        public_telegram_identity(obj)


def test_real_evidence_confirms_scoped_mappings_without_credentials_or_profiles():
    path = Path(__file__).parents[1] / "docs/evidence/phase2-mappings-20261011T023057915347Z.json"
    proof = json.loads(path.read_text(encoding="utf-8"))
    assert len(proof["checks"]) == 4
    assert {row["source"] for row in proof["checks"]} == {"portals", "tonnel"}
    assert {row["telegram"]["title"] for row in proof["checks"]} == {
        "Fresh Socks", "Lucky Locket",
    }
    assert all("owner" not in row["telegram"] for row in proof["checks"])
    tonnel_checks = [row for row in proof["checks"] if row["source"] == "tonnel"]
    assert {row["telegram"]["number"] for row in tonnel_checks} == {15184, 8236}
    assert all(row["telegram"]["base_gift_id"] == "5872744075014177223" for row in tonnel_checks)
