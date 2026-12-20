"""Provider actors are pseudonymous correction data, never execution truth."""

import base64
import binascii
import json
from datetime import timedelta

from app.domain import utcnow
from app.getgems import history_fact


def event(at, seller, buyer):
    return {
        "address": "EQ" + "A" * 46,
        "collectionAddress": "EQ" + "B" * 46,
        "time": (at - timedelta(minutes=1)).isoformat(),
        "lt": "123",
        "hash": "a" * 64,
        "typeData": {
            "type": "sold",
            "currency": "TON",
            "price": "10",
            "priceNano": "10000000000",
            "oldOwner": seller,
            "newOwner": buyer,
        },
    }


def friendly(account):
    body = b"\x11\x00" + bytes.fromhex(account)
    checksum = binascii.crc_hqx(body, 0).to_bytes(2, "big")
    return base64.urlsafe_b64encode(body + checksum).decode().rstrip("=")


def test_actors_private_and_raw_friendly_wallet_forms_normalize():
    at = utcnow()
    account = "ab" * 32
    raw = "0:" + account
    encoded = friendly(account)
    first = history_fact(event(at, raw, encoded), at, "audit")
    payload = first["payload"]
    assert payload["provider_seller_key"] == payload["provider_buyer_key"]
    assert len(payload["provider_buyer_key"]) == 64
    serialized = json.dumps(payload)
    assert raw not in serialized
    assert encoded not in serialized
    assert "oldOwner" not in serialized
    assert "newOwner" not in serialized
    assert payload["execution_confirmed"] is False
    assert payload["learning_sale_label_eligible"] is False


def test_actor_correction_changes_append_only_version_not_logical_event():
    at = utcnow()
    first = history_fact(event(at, "0:" + "ab" * 32, None), at, "audit")
    corrected = history_fact(event(at, "0:" + "cd" * 32, None), at, "audit")
    assert first["payload"]["provider_event_key"] == corrected["payload"]["provider_event_key"]
    assert first["record_key"] != corrected["record_key"]
    replay = history_fact(event(at, "0:" + "cd" * 32, None), at, "audit")
    assert corrected["record_key"] == replay["record_key"]


def test_invalid_or_missing_provider_actor_is_unknown_without_private_raw():
    at = utcnow()
    payload = history_fact(event(at, "private-invalid-wallet", None), at, "audit")["payload"]
    assert "provider_seller_key" not in payload
    assert "provider_buyer_key" not in payload
    assert "private-invalid-wallet" not in json.dumps(payload)
