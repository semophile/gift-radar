"""Bounded plain-text rendering of frozen evidence. No hindsight explanations."""

import re
from urllib.parse import urlsplit

from app.adapters.listing_links import exact_url

TOKEN = re.compile(r"\b[0-9]{8,12}:[A-Za-z0-9_-]{30,}\b")


def safe(value, limit=160):
    if value is None:
        return "unknown"
    return TOKEN.sub("[redacted]", str(value)).replace("\r", " ").replace("\n", " ")[:limit]


def gift_url(value):
    if not isinstance(value, str) or len(value) > 1024:
        return None
    try:
        u = urlsplit(value)
        port = u.port
    except ValueError:
        return None
    if u.hostname == "t.me" and u.path == "/tonnel_network_bot/gift":
        native = u.query.removeprefix("startapp=")
        return exact_url(value, "tonnel", native)
    if (
        u.scheme != "https"
        or u.username
        or u.password
        or port not in (None, 443)
        or u.query
        or u.fragment
    ):
        return None
    if u.hostname == "t.me" and not re.fullmatch(r"/nft/[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*", u.path):
        return None
    if u.hostname not in (
        "t.me",
        "getgems.io",
        "portal-market.com",
        "portals.market",
        "marketplace.tonnel.network",
    ):
        return None
    if "/api/" in u.path:
        return None
    return value
