"""Synthetic TONAPI contract tests. No live key or network required."""

import copy
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.adapters.tonapi import TonapiClient, address, allowed, retry_after
from app.config import Settings
from app.tonapi import classify, transactions, verify

AT = datetime(2026, 10, 10, tzinfo=UTC)
NFT, COLLECTION, SALE, SELLER, BUYER = ["0:" + str(n) * 64 for n in range(1, 6)]


@pytest.fixture
def chain():
    def tx(h, account, incoming=None, out=()):
        return {
            "hash": h * 64,
            "account": {"address": account},
            "success": True,
            "aborted": False,
            "utime": int(AT.timestamp()),
            "raw": "b5ee9c72",
            "state_update_old": "a" * 64,
            "state_update_new": "b" * 64,
            "in_msg": incoming,
            "out_msgs": list(out),
        }

    incoming = {
        "hash": "c" * 64,
        "source": {"address": SALE},
        "destination": {"address": NFT},
        "bounced": False,
        "op_code": "0x5fcc3d14",
        "decoded_body": {"new_owner": BUYER},
    }
    payout = {
        "hash": "d" * 64,
        "source": {"address": SALE},
        "destination": {"address": SELLER},
        "value": 900000000,
        "bounced": False,
    }
    nft_tx = tx("6", NFT, incoming)
    root = tx(
        "7",
        SALE,
        {
            "source": {"address": BUYER},
            "destination": {"address": SALE},
            "value": 1100000000,
            "bounced": False,
        },
        [payout, incoming],
    )
    trace = {
        "transaction": root,
        "interfaces": [],
        "children": [
            {"transaction": nft_tx, "interfaces": ["nft_item"]},
            {"transaction": tx("8", SELLER, payout), "interfaces": []},
        ],
    }
    candidate = {
        "id": "synthetic-candidate",
        "nft_address": NFT,
        "collection_address": COLLECTION,
        "transaction_hash": "7" * 64,
        "gift_id": "synthetic-canonical",
        "identity_known_at": (AT - timedelta(hours=1)).isoformat(),
        "observed_at": AT.isoformat(),
        "event_at": AT.isoformat(),
    }
    nft = {
        "address": NFT,
        "collection": {"address": COLLECTION},
        "verified": True,
        "owner": {"address": BUYER},
    }
    contract = {
        "address": SALE,
        "contract_type": "sale-contract",
        "nft_address": NFT,
        "seller": SELLER,
        "observed_at": (AT - timedelta(minutes=5)).isoformat(),
        "known_at": (AT - timedelta(minutes=4)).isoformat(),
        "evidence_id": "synthetic-contract",
    }
    return candidate, nft, trace, contract


def test_strong_execution_keeps_price_unknown_and_shadow_labels(chain):
    candidate, nft, trace, contract = chain
    result = classify(candidate, nft, trace, None, AT + timedelta(minutes=1), contract)
    assert result["verification_status"] == "EXECUTION_VERIFIED"
    assert result["nft_transfer_observed"] and result["value_transfer_observed"]
    assert result["execution_amount"] is None and not result["execution_price_verified"]
    assert result["learning_sale_label_eligible"] is False
    assert result["execution_confirmed"] is False
    assert result["buyer_payment_nano"] == "1100000000"


def test_transfer_not_sale_and_current_owner_never_historical_proof(chain):
    candidate, nft, trace, _ = chain
    result = classify(candidate, nft, trace, None, AT + timedelta(minutes=1))
    assert result["verification_status"] == "NFT_TRANSFER_VERIFIED"
    changed = copy.deepcopy(nft)
    changed["owner"] = {"address": SELLER}
    alternate = classify(candidate, changed, trace, None, AT + timedelta(minutes=1))
    assert alternate["verification_status"] == result["verification_status"]


def test_action_alone_emulation_ambiguity_identity_disagreement(chain):
    candidate, nft, trace, contract = chain
    action = {"actions": [{"type": "NftPurchase"}]}
    changed = copy.deepcopy(trace)
    changed["children"] = []
    assert (
        classify(candidate, nft, changed, action, AT + timedelta(minutes=1), contract)[
            "verification_status"
        ]
        == "NO_MATCH"
    )
    changed = copy.deepcopy(trace)
    second = copy.deepcopy(changed["children"][0])
    second["transaction"]["hash"] = "9" * 64
    changed["children"].append(second)
    assert (
        classify(candidate, nft, changed, action, AT + timedelta(minutes=1), contract)[
            "verification_status"
        ]
        == "AMBIGUOUS"
    )
    changed = copy.deepcopy(nft)
    changed["collection"]["address"] = SELLER
    assert (
        classify(candidate, changed, trace, action, AT + timedelta(minutes=1))[
            "verification_status"
        ]
        == "CONTRADICTED"
    )
    with pytest.raises(ValueError, match="untrusted"):
        transactions({**trace, "emulated": True})
    with pytest.raises(ValueError, match="duplicate"):
        transactions({**trace, "children": trace["children"] * 2})


def test_future_identity_transfer_and_contract_knowledge_rejected(chain):
    candidate, nft, trace, contract = chain
    future = {**candidate, "identity_known_at": (AT + timedelta(hours=1)).isoformat()}
    assert classify(future, nft, trace, None, AT)["verification_status"] == "TONAPI_UNAVAILABLE"
    contract = {**contract, "known_at": (AT + timedelta(hours=1)).isoformat()}
    assert (
        classify(candidate, nft, trace, None, AT, contract)["verification_status"] == "CONTRADICTED"
    )
    changed = copy.deepcopy(trace)
    changed["children"][0]["transaction"]["utime"] = int((AT + timedelta(hours=1)).timestamp())
    assert classify(candidate, nft, changed, None, AT)["verification_status"] == "NO_MATCH"


def test_allowlist_config_no_writes_no_redirect_origins():
    assert address(NFT) == NFT and allowed("/v2/nfts/" + NFT)
    assert not address("EQ" + "A" * 46)
    for path in [
        "/v2/wallet/send",
        "https://evil.invalid/v2/nfts/" + NFT,
        "/v2/nfts/" + NFT + "?api_key=secret",
        "/v2/traces/../../anything",
    ]:
        assert not allowed(path)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, tonapi_base_url="https://evil.invalid")
    assert retry_after("9999999") == 3600 and retry_after("invalid") == 0


@pytest.mark.parametrize(
    "failure", [429, 500, 404, 401, 403, "timeout", "network", "malformed", "list", 302]
)
async def test_transport_failures_never_become_negative_sale_or_leak_key(
    failure, monkeypatch, caplog
):
    async def no_wait(_):
        pass

    monkeypatch.setattr("app.adapters.tonapi.asyncio.sleep", no_wait)
    calls = []

    def handler(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("secret body must not escape", request=request)
        if failure == "network":
            raise httpx.ConnectError("secret body must not escape", request=request)
        if failure == "malformed":
            return httpx.Response(200, content=b"{broken secret}")
        if failure == "list":
            return httpx.Response(200, json=[])
        return httpx.Response(
            failure, headers={"Retry-After": "60"}, json={"secret": "not retained"}
        )

    cfg = Settings(_env_file=None, tonapi_api_key=SecretStr("synthetic-sensitive-key"))
    client = TonapiClient(cfg, httpx.MockTransport(handler))
    try:
        result = await client.read("/v2/nfts/" + NFT)
        assert result["status"] != "OK" and "sale" not in result
        assert "synthetic-sensitive-key" not in str(result) + caplog.text
        assert "secret body" not in str(result)
        assert len(calls) == (3 if failure in (500, "timeout", "network") else 1)
        if failure == 429:
            assert (await client.read("/v2/nfts/" + NFT))["status"] == "TONAPI_COOLDOWN"
    finally:
        await client.close()


async def test_reuse_success_digest_budget_and_default_missing_key(monkeypatch):
    async def no_wait(_):
        pass

    monkeypatch.setattr("app.adapters.tonapi.asyncio.sleep", no_wait)
    cfg = Settings(_env_file=None, tonapi_api_key=SecretStr("synthetic-key"))
    client = TonapiClient(
        cfg, httpx.MockTransport(lambda r: httpx.Response(200, json={"address": NFT}))
    )

    async def denied():
        return False

    try:
        first = await client.read("/v2/nfts/" + NFT)
        assert first == await client.read("/v2/nfts/" + NFT)
        assert len(first["digest"]) == 64 and client.metrics["requests_total"] == 2
        client.reserve = denied
        assert (await client.read("/v2/nfts/" + NFT))["status"] == "TONAPI_BUDGET_EXHAUSTED"
        assert client.metrics["requests_total"] == 2
        with pytest.raises(ValueError):
            await client.read("/v2/wallet/send")
    finally:
        await client.close()
    client = TonapiClient(Settings(_env_file=None))
    try:
        assert (await client.read("/v2/nfts/" + NFT))["status"] == "TONAPI_NOT_CONFIGURED"
    finally:
        await client.close()


async def test_verifier_parser_failure_is_unavailable_not_negative(chain, monkeypatch):
    candidate, _, _, _ = chain
    cfg = Settings(_env_file=None, tonapi_api_key=SecretStr("synthetic-key"))
    client = TonapiClient(cfg, httpx.MockTransport(lambda r: httpx.Response(200, json={})))

    async def no_wait(_):
        pass

    monkeypatch.setattr("app.adapters.tonapi.asyncio.sleep", no_wait)
    try:
        result = await verify(client, candidate)
        assert result["verification_status"] == "TONAPI_UNAVAILABLE"
        assert result["learning_sale_label_eligible"] is False
    finally:
        await client.close()


async def test_bounded_verifier_full_path_and_duplicate_trace_logical_identity(chain, monkeypatch):
    candidate, nft, trace, contract = chain
    calls = []

    def response(request):
        calls.append(request.url.path)
        body = (
            nft
            if "/nfts/" in request.url.path
            else trace
            if "/traces/" in request.url.path
            else {
                "actions": [
                    {
                        "type": "NftPurchase",
                        "status": "ok",
                        "NftPurchase": {
                            "nft": {"address": NFT},
                            "buyer": {"address": BUYER},
                            "seller": {"address": SELLER},
                        },
                    }
                ]
            }
        )
        return httpx.Response(200, json=body)

    async def no_wait(_):
        pass

    monkeypatch.setattr("app.adapters.tonapi.asyncio.sleep", no_wait)
    client = TonapiClient(
        Settings(_env_file=None, tonapi_api_key=SecretStr("synthetic")),
        httpx.MockTransport(response),
    )
    try:
        first = await verify(client, candidate, contract)
        second = await verify(client, {**candidate, "id": "duplicate-provider-candidate"}, contract)
        assert first["verification_status"] == second["verification_status"] == "EXECUTION_VERIFIED"
        assert first["logical_execution_id"] == second["logical_execution_id"]
        assert first["execution_amount"] is second["execution_amount"] is None
        assert not first["learning_sale_label_eligible"] and len(calls) == 6
    finally:
        await client.close()
