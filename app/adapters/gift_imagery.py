"""Fixed public CDN image transport; API credentials never reach the image host."""

from urllib.parse import urlsplit

import httpx

MAX_BYTES = 4_000_000


def image_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("visual_image_url_invalid")
    u = urlsplit(value)
    if (
        u.scheme != "https"
        or u.hostname != "i.getgems.io"
        or u.port not in (None, 443)
        or u.username
        or u.password
        or u.query
        or u.fragment
        or not u.path.startswith("/")
    ):
        raise ValueError("visual_image_origin_denied")
    return value


async def fetch_image(url: str, transport=None) -> bytes:
    url = image_url(url)
    async with httpx.AsyncClient(
        timeout=15, follow_redirects=False, trust_env=False, transport=transport
    ) as client:
        async with client.stream(
            "GET", url, headers={"Accept": "image/png,image/jpeg,image/webp"}
        ) as r:
            if r.status_code != 200:
                raise ValueError("visual_image_http_unavailable")
            if r.headers.get("content-type", "").split(";")[0] not in (
                "image/png",
                "image/jpeg",
                "image/webp",
            ):
                raise ValueError("visual_image_type_unsupported")
            size = r.headers.get("content-length")
            if size and (not size.isdigit() or int(size) > MAX_BYTES):
                raise ValueError("visual_image_size_exceeded")
            content = bytearray()
            async for chunk in r.aiter_bytes():
                content.extend(chunk)
                if len(content) > MAX_BYTES:
                    raise ValueError("visual_image_size_exceeded")
            return bytes(content)
