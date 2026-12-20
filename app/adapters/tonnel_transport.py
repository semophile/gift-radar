"""Tonnel's browser-compatible TLS transport behind the shared read-only guard."""

import httpx
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from app.adapters.http import MarketHTTPError
from app.config import Settings


class TonnelTransport(httpx.AsyncBaseTransport):
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._session: AsyncSession | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if (
            request.method != "POST"
            or url.scheme != "https"
            or url.host != "gifts2.tonnel.network"
            or url.port not in (None, 443)
            or url.raw_path != b"/api/pageGifts"
            or url.userinfo
            or url.fragment
        ):
            raise MarketHTTPError("endpoint_not_allowed")
        if "cookie" in request.headers:
            raise MarketHTTPError("cookie_not_allowed")
        if self._session is None:
            # No internal retries, cookies, proxies or redirects; the outer guard owns policy.
            self._session = AsyncSession(
                impersonate="chrome",
                trust_env=False,
                verify=True,
                allow_redirects=False,
                max_redirects=0,
                discard_cookies=True,
                retry=0,
                max_clients=1,
                timeout=self._settings.request_timeout_seconds,
            )
        body = bytearray()
        oversized = False

        def receive(chunk: bytes) -> int:
            nonlocal oversized
            # libcurl delivers decoded bytes; stop before buffering an oversized response.
            if len(body) + len(chunk) > self._settings.http_max_response_bytes:
                oversized = True
                return 0
            body.extend(chunk)
            return len(chunk)

        # Keep the pinned TLS profile's coherent browser defaults rather than httpx's defaults.
        excluded = {"user-agent", "accept-encoding", "host", "connection", "content-length"}
        headers = [
            (key, value)
            for key, value in request.headers.multi_items()
            if key.lower() not in excluded
        ]
        try:
            response = await self._session.request(
                "POST",
                str(url),
                headers=headers,
                data=await request.aread(),
                content_callback=receive,
                allow_redirects=False,
                discard_cookies=True,
            )
        except RequestException as exc:
            if oversized:
                raise MarketHTTPError("response_too_large") from None
            if exc.code == 28:
                raise httpx.TimeoutException("request_timeout") from None
            raise httpx.TransportError("transport_error") from None
        if oversized:
            raise MarketHTTPError("response_too_large")
        # curl already decompressed the body. Never feed its cookies to httpx's cookie jar.
        excluded_response = {
            "content-encoding",
            "content-length",
            "transfer-encoding",
            "set-cookie",
            "set-cookie2",
        }
        response_headers = [
            (key, value)
            for key, value in response.headers.multi_items()
            if key.lower() not in excluded_response
        ]
        return httpx.Response(response.status_code, headers=response_headers, content=bytes(body))

    async def aclose(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None
