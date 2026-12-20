"""Public Fragment research observations, deliberately not marketplace listings.

No authentication, redirects, pagination, executable prices or sale inference.
The public HTML contract currently cannot establish verified listing identity.
"""

import asyncio
import re
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Any

import httpx


@dataclass(frozen=True)
class FragmentObservation:
    observed_at: datetime
    status: str
    http_status: int | None
    gift_paths: tuple[str, ...] = ()
    unavailable_cards: int = 0
    pagination_present: bool = False
    complete: bool = False
    identity_verified: bool = False
    listings_verified: bool = False
    sales_verified: bool = False
    prices_usable: bool = False
    historical_claims: tuple[dict[str, Any], ...] = ()
    source_quote_proxies: tuple[dict[str, Any], ...] = ()

    def safe_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["observed_at"] = self.observed_at.isoformat()
        return result


class _CatalogParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.paths: set[str] = set()
        self.unavailable = 0
        self.pagination = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = (values.get("class") or "").split()
        if "tm-status-unavail" in classes:
            self.unavailable += 1
        if "data-next-offset" in values:
            self.pagination = True
        path = (values.get("href") or "").split("?", 1)[0].split("#", 1)[0]
        if tag == "a" and re.fullmatch(r"/gift/[a-zA-Z][a-zA-Z0-9]*-[1-9][0-9]{0,12}", path):
            self.paths.add(path)


class FragmentResearchProbe:
    """One GET per probe, at most hourly by default, independent of collectors."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        interval_seconds: float = 3600,
    ) -> None:
        if interval_seconds < 1:
            raise ValueError("fragment_interval_too_short")
        self.interval = interval_seconds
        self._lock = asyncio.Lock()
        self._next = 0.0
        self._last: FragmentObservation | None = None
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=15,
            trust_env=False,
            follow_redirects=False,
        )

    async def observe(self) -> FragmentObservation:
        async with self._lock:
            if self._last is not None and time.monotonic() < self._next:
                return self._last
            self._next = time.monotonic() + self.interval
            now = datetime.now(UTC)
            try:
                self._client.cookies.clear()
                # Literal URL: neither credentials nor external candidates are accepted.
                async with self._client.stream("GET", "https://fragment.com/gifts") as response:
                    if response.status_code != 200:
                        status = (
                            "BLOCKED" if response.status_code in (401, 403, 429) else "UNAVAILABLE"
                        )
                        self._last = FragmentObservation(now, status, response.status_code)
                        return self._last
                    if "text/html" not in response.headers.get("content-type", "").lower():
                        self._last = FragmentObservation(now, "UNVERIFIED_CONTENT", 200)
                        return self._last
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > 2_000_000:
                            self._last = FragmentObservation(now, "RESPONSE_TOO_LARGE", 200)
                            return self._last
                    parser = _CatalogParser()
                    parser.feed(chunks.decode("utf-8", errors="replace"))
                    self._last = FragmentObservation(
                        now,
                        "PUBLIC_HTML_UNVERIFIED" if parser.paths else "UNVERIFIED_CONTENT",
                        200,
                        tuple(sorted(parser.paths))[:100],
                        parser.unavailable,
                        parser.pagination,
                    )
                    proxies: tuple[dict[str, Any], ...] = ()
                    await asyncio.sleep(1)
                    self._client.cookies.clear()
                    async with self._client.stream(
                        "GET",
                        "https://fragment.com/gifts?filter=sale",
                    ) as sale_catalog:
                        if sale_catalog.status_code == 200:
                            sale_body = bytearray()
                            async for chunk in sale_catalog.aiter_bytes():
                                sale_body.extend(chunk)
                                if len(sale_body) > 2_000_000:
                                    break
                            if len(sale_body) <= 2_000_000:
                                proxies = parse_source_quote_proxies(
                                    sale_body.decode("utf-8", "replace"),
                                    datetime.now(UTC),
                                )
                    claims = []
                    paths = self._last.gift_paths
                    offset = (int(now.timestamp() // 3600) * 2) % len(paths) if paths else 0
                    selected = tuple(
                        paths[(offset + i) % len(paths)] for i in range(min(2, len(paths)))
                    )
                    for path in selected:
                        await asyncio.sleep(1)
                        self._client.cookies.clear()
                        url = "https://fragment.com" + path
                        async with self._client.stream("GET", url) as detail:
                            if detail.status_code != 200:
                                continue
                            body = bytearray()
                            async for chunk in detail.aiter_bytes():
                                body.extend(chunk)
                                if len(body) > 2_000_000:
                                    break
                            if len(body) <= 2_000_000:
                                claim = parse_historical_claim(
                                    path,
                                    body.decode("utf-8", "replace"),
                                    datetime.now(UTC),
                                )
                                if claim is not None:
                                    claims.append(claim)
                    if claims or proxies:
                        self._last = FragmentObservation(
                            datetime.now(UTC),
                            "PUBLIC_OBSERVATIONS_UNVERIFIED_IDENTITY",
                            200,
                            self._last.gift_paths,
                            parser.unavailable,
                            parser.pagination,
                            historical_claims=tuple(claims),
                            source_quote_proxies=proxies,
                        )
            except (httpx.HTTPError, ValueError):
                self._last = FragmentObservation(now, "NETWORK_ERROR", None)
            finally:
                self._client.cookies.clear()
            return self._last

    async def close(self) -> None:
        await self._client.aclose()


def parse_historical_claim(
    path: str,
    markup: str,
    observed_at: datetime,
) -> dict[str, Any] | None:
    """Explicit public sold facts only; no owner, transfer-to-sale or receipt inference."""
    if not re.fullmatch(r"/gift/[a-zA-Z][a-zA-Z0-9]*-[1-9][0-9]{0,12}", path):
        return None
    if not re.search(r'class="[^"]*tm-section-header-status[^\"]*">\s*Sold\s*<', markup):
        return None
    sale = re.search(
        r"<th[^>]*>\s*Sale Price\s*</th>.*?</thead>\s*<tbody>\s*<td>.*?"
        r'<div class="[^"]*\bicon-ton\b[^"]*">\s*([0-9,.]+)\s*</div>',
        markup,
        re.S,
    )
    number_pattern = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
    if sale is None or not re.fullmatch(number_pattern, sale[1]):
        return None
    try:
        price = Decimal(sale[1].replace(",", ""))
    except InvalidOperation:
        return None
    if price <= 0:
        return None
    purchased = re.search(r'Purchased on\s*<time datetime="([^"]{1,40})"', markup)
    event_at = None
    if purchased:
        try:
            parsed = datetime.fromisoformat(purchased[1])
            if parsed.tzinfo is not None and parsed <= observed_at:
                event_at = parsed.astimezone(UTC).isoformat()
        except ValueError:
            pass
    return {
        "source_subject": path,
        "status": "Sold",
        "reported_sale_price": str(price),
        "currency": "TON",
        "basis": "public_reported_historical_sale",
        "event_at": event_at,
        "observed_at": observed_at.isoformat(),
        "canonical_gift_id": None,
        "identity_verified": False,
        "execution_confirmed": False,
        "listing_id": None,
        "ownership_transfer_rows": len(re.findall(r">\s*Transferred\s*<", markup)),
    }


def parse_source_quote_proxies(markup: str, observed_at: datetime) -> tuple[dict[str, Any], ...]:
    """Visible exact For sale card quote; page path is not a listing/receipt ID."""
    quotes = []
    for card in re.findall(r'<a\b[^>]*class="[^"]*tm-grid-item[^\"]*"[^>]*>.*?</a>', markup, re.S):
        path_match = re.search(
            r'href="(/gift/[A-Za-z][A-Za-z0-9]*-[1-9][0-9]{0,12})(?:\?[^\"]*)?"',
            card,
        )
        status = re.search(r'class="[^"]*\btm-grid-item-status\b[^\"]*">\s*([^<]+)\s*<', card)
        price = re.search(
            r'class="[^"]*\btm-grid-item-value\b[^\"]*\bicon-ton\b[^\"]*">\s*([0-9,.]+)\s*<',
            card,
        )
        if path_match is None or status is None or price is None or status[1].strip() != "For sale":
            continue
        if not re.fullmatch(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?", price[1]):
            continue
        amount = Decimal(price[1].replace(",", ""))
        if amount <= 0:
            continue
        quotes.append(
            {
                "source_subject": path_match[1],
                "status": "For sale",
                "reported_ask_proxy": str(amount),
                "currency": "TON",
                "basis": "public_source_quote_proxy",
                "observed_at": observed_at.isoformat(),
                "canonical_gift_id": None,
                "identity_verified": False,
                "listing_id": None,
                "purchase_available_verified": False,
                "execution_confirmed": False,
                "learning_label_eligible": False,
            }
        )
        if len(quotes) >= 100:
            break
    return tuple(quotes)
