from datetime import UTC, datetime

import httpx
import pytest

from app.adapters.fragment import (
    FragmentResearchProbe,
    parse_historical_claim,
    parse_source_quote_proxies,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [401, 403, 429, 302, 500])
async def test_fragment_failure_no_claims_or_secrets(code):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(code, text="private owner wallet cookie secret", headers={
            "location": "https://other.example/private", "set-cookie": "secret=private",
        })

    probe = FragmentResearchProbe(transport=httpx.MockTransport(handler))
    result = await probe.observe()
    assert not result.listings_verified and not result.sales_verified
    assert not result.prices_usable and not result.identity_verified
    assert "private" not in str(result.safe_dict())
    assert await probe.observe() == result
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert str(requests[0].url) == "https://fragment.com/gifts"
    assert "cookie" not in requests[0].headers
    assert "authorization" not in requests[0].headers
    await probe.close()


@pytest.mark.asyncio
async def test_fragment_public_markup_remains_unverified():
    markup = '''<a href="/gift/plushpepe-1821?collection=all"><span class="tm-status-unavail">
      <b class="tm-value">88,888</b></span></a>
      <a href="https://evil.example/gift/x-1">secret owner</a>
      <div data-next-offset="private-token"></div>'''
    probe = FragmentResearchProbe(transport=httpx.MockTransport(lambda _: httpx.Response(
        200, text=markup, headers={"content-type": "text/html"},
    )))
    result = await probe.observe()
    assert result.gift_paths == ("/gift/plushpepe-1821",)
    assert result.unavailable_cards == 1
    assert result.pagination_present
    assert not result.complete and not result.prices_usable
    assert "private-token" not in str(result.safe_dict())
    assert "88,888" not in str(result.safe_dict())
    await probe.close()


def test_fragment_rate_floor():
    with pytest.raises(ValueError, match="interval"):
        FragmentResearchProbe(interval_seconds=0)


@pytest.mark.asyncio
async def test_fragment_network_failure_safe():
    def handler(request):
        raise httpx.ConnectError("private response", request=request)

    probe = FragmentResearchProbe(transport=httpx.MockTransport(handler))
    result = await probe.observe()
    assert result.status == "NETWORK_ERROR"
    assert "private" not in str(result.safe_dict())
    await probe.close()


SOLD = '''<span class="tm-section-header-status tm-status-unavail">Sold</span>
<table><thead><th>Sale Price</th><th>Owner</th></thead><tbody><td>
<div class="tm-value icon-ton">88,888</div></td><td>PRIVATE OWNER WALLET</td></tbody>
</table>Purchased on <time datetime="2026-02-05T14:41:27+00:00">date</time>
<td>Transferred</td><td>Transferred</td>'''


def test_explicit_sale_is_only_historical_report_not_receipt():
    result = parse_historical_claim(
        "/gift/plushpepe-1821", SOLD, datetime(2026, 10, 12, tzinfo=UTC),
    )
    assert result is not None
    assert result["reported_sale_price"] == "88888"
    assert result["currency"] == "TON"
    assert result["event_at"] == "2026-02-05T14:41:27+00:00"
    assert result["ownership_transfer_rows"] == 2
    assert not result["execution_confirmed"] and not result["identity_verified"]
    assert "PRIVATE" not in str(result)


@pytest.mark.parametrize("replacement", ["Current Bid", "Minimum Bid", "Price"])
def test_other_price_labels_not_sales(replacement):
    assert parse_historical_claim(
        "/gift/x-1", SOLD.replace("Sale Price", replacement), datetime.now(UTC),
    ) is None


def test_future_or_timezone_missing_event_unavailable():
    result = parse_historical_claim("/gift/x-1", SOLD, datetime(2025, 1, 1, tzinfo=UTC))
    assert result is not None and result["event_at"] is None
    result = parse_historical_claim(
        "/gift/x-1", SOLD.replace("+00:00", ""), datetime.now(UTC),
    )
    assert result is not None and result["event_at"] is None


def test_transfer_and_unavailable_are_not_sales():
    assert parse_historical_claim("/gift/x-1", SOLD.replace(
        ">Sold<", ">Unavailable<",
    ), datetime.now(UTC)) is None
    assert parse_historical_claim("https://other/gift/x-1", SOLD, datetime.now(UTC)) is None


@pytest.mark.parametrize("status", ["Sold", "Unavailable", "On auction", "For sale"])
def test_source_quotes_require_exact_visible_for_sale_label(status):
    markup = f'''<a href="/gift/snakebox-43343?collection=all" class="tm-grid-item">
    <div class="tm-grid-item-value tm-value icon-before icon-ton">4</div>
    <div class="tm-grid-item-status tm-status-avail">{status}</div>
    <input type="hidden" value="9999">hidden auction message
    </a>'''
    result = parse_source_quote_proxies(markup, datetime.now(UTC))
    if status != "For sale":
        assert result == ()
        return
    assert len(result) == 1
    assert result[0]["reported_ask_proxy"] == "4"
    assert result[0]["listing_id"] is None
    assert not result[0]["learning_label_eligible"]
    assert not result[0]["purchase_available_verified"]
