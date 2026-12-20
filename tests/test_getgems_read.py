import httpx
import pytest
from pydantic import SecretStr

from app.adapters.getgems_read import ReadApi, allowed
from app.config import Settings


def test_key_loads_from_environment_without_repr(monkeypatch):
    monkeypatch.setenv("GETGEMS_API_KEY", "synthetic-private-api-key")
    cfg = Settings(_env_file=None)
    assert cfg.getgems_api_key.get_secret_value() == "synthetic-private-api-key"
    assert "synthetic-private-api-key" not in repr(cfg)


@pytest.mark.parametrize(
    "path",
    [
        "/v1/gifts/offchain/owner/x",
        "/v1/nfts/buy-fix-price/x",
        "/v1/nft/reindex/x",
        "/auth/ton-proof",
        "https://evil.example/v1/gifts/collections",
        "/v1/gifts/collections?secret=x",
        "/v1/nft/history/../reindex",
    ],
)
def test_write_special_wallet_and_nonexact_paths_rejected(path):
    assert not allowed(path)


async def test_auth_read_cursor_no_mutation_or_secret_leak():
    requests = []

    async def handle(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.url.host == "api.getgems.io"
        assert request.headers["Authorization"] == "private-test-key"
        return httpx.Response(401, json={"secret": "private-test-key"})

    client = ReadApi(SecretStr("private-test-key"), httpx.MockTransport(handle))
    result = await client.read("/v1/nfts/history/gifts", after="native-cursor")
    assert result["status"] == "AUTH_REJECTED"
    assert "private-test-key" not in str(result)
    assert requests[0].url.params["after"] == "native-cursor"
    with pytest.raises(ValueError):
        await client.read("/v1/nft/reindex/x")
    assert len(requests) == 1
    await client.close()


# Security and pacing checks use a deterministic clock; no authenticated network
# requests and no wall-clock sleeping occur in these tests.
class FakeClock:
    def __init__(self):
        self.wall = 1_800_000_000.0
        self.monotonic = 100.0
        self.sleeps = []

    async def sleep(self, seconds):
        import asyncio

        self.sleeps.append(seconds)
        self.wall += seconds
        self.monotonic += seconds
        await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def read_api_clock(monkeypatch):
    import app.adapters.getgems_read as module

    clock = FakeClock()
    module._RATE_STATES.clear()
    monkeypatch.setattr(module, "_wall_time", lambda: clock.wall)
    monkeypatch.setattr(module, "_monotonic", lambda: clock.monotonic)
    monkeypatch.setattr(module, "_sleep", clock.sleep)
    yield clock
    module._RATE_STATES.clear()


ADDRESS = "EQ" + "a" * 46
RAW_ADDRESS = "0:" + "1" * 64


@pytest.mark.parametrize(
    "path",
    [
        "/v1/gifts/collections",
        "/v1/gifts/collections/top",
        "/v1/collections/top",
        "/v1/nfts/history/gifts",
        "/v1/nfts/offchain/on-sale/gifts",
        "/v1/server-status",
        *[
            prefix + ADDRESS
            for prefix in (
                "/v1/collection/",
                "/v1/collection/attributes/",
                "/v1/collection/basic-info/",
                "/v1/collection/history/",
                "/v1/collection/stats-count/",
                "/v1/collection/stats/",
                "/v1/nft/",
                "/v1/nft/history/",
                "/v1/nfts/collection/",
                "/v1/nfts/on-sale/",
                "/v1/nfts/offchain/on-sale/",
                "/v1/offers/collection/",
                "/v1/offers/nft/",
            )
        ],
        "/v1/nft/history/" + RAW_ADDRESS,
    ],
)
def test_only_documented_collection_nft_gift_reads_allowed(path):
    assert allowed(path)


@pytest.mark.parametrize(
    "path",
    [
        "/v1/gifts/offchain/" + ADDRESS + "/owner/" + ADDRESS,
        "/v1/collection/top-owners/" + ADDRESS,
        "/v1/collection/user-search/" + ADDRESS + "/" + ADDRESS,
        "/v1/nfts/collection/" + ADDRESS + "/owner/" + ADDRESS,
        "/v1/nfts/owner/" + ADDRESS,
        "/v1/offers/by-user/" + ADDRESS,
        "/v1/user-trading-info/" + ADDRESS,
        "/v1/nft/history/" + "EQ" + "a" * 45,
        "/v1/nft/history/" + "EQ" + "a" * 47,
        "/v1/nft/history/" + ADDRESS + "?limit=1",
        "/v1/nft/history/" + ADDRESS + "#fragment",
        "/v1/nft/history/" + ADDRESS + "/../reindex",
        "/v1/nft/history/" + ADDRESS + "%2f..",
        "/v1/nft/history/1234567",
        "/v1/nft/history/0:" + "x" * 64,
        "//evil.example/v1/gifts/collections",
        "/v1/gifts/collections/",
        "/v1/nfts/updates",
    ],
)
def test_user_wallet_special_routes_and_address_tricks_denied(path):
    assert not allowed(path)


async def test_documented_history_query_serialization_and_cursor(read_api_clock):
    requests = []

    async def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"success": True, "response": {"items": []}})

    client = ReadApi(SecretStr("synthetic-key"), httpx.MockTransport(handle))
    cursor = "opaque&owner=untrusted?part#fragment"
    result = await client.read(
        "/v1/nft/history/" + ADDRESS,
        limit=100,
        after=cursor,
        types=("sold", "transfer", "sold"),
        min_time=1_800_000_000_123,
        max_time=1_800_000_000_456,
        reverse=True,
    )
    assert result["status"] == "OK"
    params = requests[0].url.params
    assert params["limit"] == "100"
    assert params["after"] == cursor
    assert params.get_list("types") == ["sold", "transfer"]
    assert params["minTime"] == "1800000000123"
    assert params["maxTime"] == "1800000000456"
    assert params["reverse"] == "true"
    assert "owner" not in params
    assert read_api_clock.sleeps == []
    await client.close()


@pytest.mark.parametrize(
    "query",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": True},
        {"limit": 1.0},
        {"after": "x" * 1025},
        {"after": 1},
        {"minTime": 0},
        {"maxTime": -1},
        {"minTime": True},
        {"maxTime": 2**63},
        {"minTime": 12.5},
        {"minTime": 20, "maxTime": 19},
        {"types": ["unknown"]},
        {"types": "sold"},
        {"types": []},
        {"types": ["sold", 1]},
        {"reverse": "true"},
        {"user_auth": "must-never-send"},
        {"owner": ADDRESS},
        {"addRarity": True},
        {"kind": "day"},
    ],
)
async def test_bad_or_undocumented_queries_rejected_before_network(query):
    async def handle(request):
        pytest.fail("invalid query cannot reach the API")

    client = ReadApi(SecretStr("synthetic-key"), httpx.MockTransport(handle))
    with pytest.raises(ValueError, match="^getgems_"):
        await client.read("/v1/nfts/history/gifts", query=query)
    await client.close()


async def test_endpoint_specific_queries_and_fixed_host_after_base_url_change():
    requests = []

    async def handle(request):
        requests.append(request)
        assert request.url.host == "api.getgems.io"
        assert request.url.path.startswith("/public-api/v1/")
        assert request.method == "GET"
        return httpx.Response(200, json={"success": True, "response": {}})

    client = ReadApi(SecretStr("synthetic-key"), httpx.MockTransport(handle))
    client.client.base_url = "https://evil.example"
    await client.read("/v1/gifts/collections/top", kind="week", limit=10)
    await client.read("/v1/nft/" + ADDRESS, add_rarity=True)
    await client.read("/v1/server-status")
    assert requests[0].url.params["kind"] == "week"
    assert dict(requests[1].url.params) == {"addRarity": "true"}
    assert not requests[2].url.params
    with pytest.raises(ValueError):
        await client.read("/v1/server-status", after="cursor")
    with pytest.raises(ValueError):
        await client.read("/v1/nft/" + ADDRESS, limit=2)
    assert len(requests) == 3
    await client.close()


async def test_shared_lock_paces_parallel_clients(read_api_clock):
    import asyncio

    starts = []

    async def handle(request):
        starts.append(read_api_clock.monotonic)
        await asyncio.sleep(0)
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(handle)
    first = ReadApi(SecretStr("first-key"), transport)
    second = ReadApi(SecretStr("second-key"), transport)
    await asyncio.gather(
        first.read("/v1/gifts/collections"),
        second.read("/v1/nfts/offchain/on-sale/gifts"),
        first.read("/v1/nfts/history/gifts"),
    )
    assert starts == [100, 101, 102]
    assert all(gap >= 1 for gap in read_api_clock.sleeps)
    await first.close()
    await second.close()


@pytest.mark.parametrize(
    ("retry_after", "expected_delay"),
    [("7", 7), ("0", 1), ("NaN", 60), ("not-a-number", 60), (None, 60)],
)
async def test_429_cooldown_shared_across_clients(read_api_clock, retry_after, expected_delay):
    responses = 0

    async def handle(request):
        nonlocal responses
        responses += 1
        if responses == 1:
            headers = {} if retry_after is None else {"Retry-After": retry_after}
            return httpx.Response(429, headers=headers, json={"secret": "synthetic-key"})
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(handle)
    first = ReadApi(SecretStr("synthetic-key"), transport)
    second = ReadApi(SecretStr("synthetic-key"), transport)
    result = await first.read("/v1/gifts/collections")
    assert result["status"] == "RATE_LIMITED"
    assert result["payload"] is None
    assert "synthetic-key" not in str(result)
    await second.read("/v1/gifts/collections")
    assert read_api_clock.sleeps == [expected_delay]
    assert responses == 2
    await first.close()
    await second.close()


async def test_http_date_retry_after_and_numeric_restart_state(read_api_clock):
    from datetime import UTC, datetime
    from email.utils import format_datetime

    import app.adapters.getgems_read as module

    retry_after = format_datetime(
        datetime.fromtimestamp(read_api_clock.wall + 9, UTC),
        usegmt=True,
    )

    async def throttled(request):
        return httpx.Response(429, headers={"Retry-After": retry_after})

    client = ReadApi(SecretStr("synthetic-key"), httpx.MockTransport(throttled))
    result = await client.read("/v1/gifts/collections")
    assert result["retry_after_seconds"] == 9
    saved = client.rate_state()
    assert saved["cooldown_until_epoch_seconds"] == read_api_clock.wall + 9
    assert all(isinstance(value, (float, int)) for value in saved.values())
    await client.close()
    # New loop/process has no shared in-memory limiter. Restored numeric metadata
    # must still preserve the server's cooldown without storing any credentials.
    module._RATE_STATES.clear()

    async def healthy(request):
        return httpx.Response(200, json={})

    restarted = ReadApi(
        SecretStr("synthetic-key"),
        httpx.MockTransport(healthy),
        rate_state=saved,
    )
    await restarted.read("/v1/gifts/collections")
    assert read_api_clock.sleeps == [9]
    await restarted.close()


async def test_only_numeric_allowlisted_rate_headers_leave_transport():
    async def handle(request):
        return httpx.Response(
            403,
            headers={
                "X-RateLimit-Limit": "400",
                "X-RateLimit-Remaining": "NaN",
                "X-RateLimit-Reset": "1800000500",
                "Set-Cookie": "secret=synthetic-private-value",
                "Authorization": "synthetic-private-value",
                "X-Private": "synthetic-private-value",
            },
            json={"secret": "synthetic-private-value"},
        )

    client = ReadApi(SecretStr("synthetic-key"), httpx.MockTransport(handle))
    result = await client.read("/v1/gifts/collections")
    assert result["status"] == "ACCESS_DENIED"
    assert result["rate_limit_limit"] == 400
    assert result["rate_limit_reset"] == 1_800_000_500
    assert "rate_limit_remaining" not in result
    assert "synthetic-private-value" not in str(result)
    assert "headers" not in result
    await client.close()


async def test_restart_preserves_configured_spacing_and_ignores_unsafe_metadata(read_api_clock):
    import app.adapters.getgems_read as module

    async def handle(request):
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(handle)
    original = ReadApi(SecretStr("synthetic-key"), transport, request_gap_seconds=2)
    await original.read("/v1/gifts/collections")
    saved = original.rate_state()
    await original.close()
    module._RATE_STATES.clear()
    saved["cooldown_until_epoch_seconds"] = float("nan")
    restarted = ReadApi(SecretStr("synthetic-key"), transport, rate_state=saved)
    await restarted.read("/v1/gifts/collections")
    await restarted.read("/v1/gifts/collections")
    assert read_api_clock.sleeps == [2, 2]
    assert restarted.rate_state()["request_gap_seconds"] == 2
    await restarted.close()


async def test_redirect_never_resends_authorization_to_other_host():
    requests = []

    async def handle(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://evil.example"})

    client = ReadApi(SecretStr("synthetic-key"), httpx.MockTransport(handle))
    result = await client.read("/v1/gifts/collections")
    assert result["status"] == "HTTP_ERROR"
    assert len(requests) == 1
    assert requests[0].url.host == "api.getgems.io"
    await client.close()


@pytest.mark.parametrize(
    ("content", "status"),
    [(b"x" * 2_000_001, "RESPONSE_TOO_LARGE"), (b"private-non-json-error", "INVALID_RESPONSE")],
    ids=["oversized-body", "invalid-json"],
)
async def test_response_size_and_invalid_json_are_safe(content, status):
    async def handle(request):
        return httpx.Response(200, content=content)

    client = ReadApi(SecretStr("synthetic-key"), httpx.MockTransport(handle))
    result = await client.read("/v1/gifts/collections")
    assert result["status"] == status
    assert result["payload"] is None
    assert "private-non-json-error" not in str(result)
    await client.close()


async def test_transport_exception_safe_and_cancellation_propagates():
    import asyncio

    async def broken(request):
        raise RuntimeError("secret-token-request-private-body")

    client = ReadApi(SecretStr("synthetic-key"), httpx.MockTransport(broken))
    result = await client.read("/v1/gifts/collections")
    assert result["status"] == "READ_UNAVAILABLE"
    assert "secret-token-request-private-body" not in str(result)
    await client.close()

    async def cancelled(request):
        raise asyncio.CancelledError

    client = ReadApi(SecretStr("synthetic-key"), httpx.MockTransport(cancelled))
    with pytest.raises(asyncio.CancelledError):
        await client.read("/v1/gifts/collections")
    await client.close()


@pytest.mark.parametrize("gap", [0, 0.999, float("inf"), float("nan"), True])
def test_request_gap_cannot_disable_pacing(gap):
    with pytest.raises(ValueError, match="getgems_request_gap_invalid"):
        ReadApi(SecretStr("synthetic-key"), request_gap_seconds=gap)


async def test_missing_key_sends_no_request():
    async def handle(request):
        pytest.fail("missing key cannot trigger network")

    client = ReadApi(None, httpx.MockTransport(handle))
    assert (await client.read("/v1/gifts/collections"))["status"] == "AUTH_KEY_REQUIRED"
    await client.close()
