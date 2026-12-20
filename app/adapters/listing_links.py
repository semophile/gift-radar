"""Pure exact-source URL contracts; never uses gift names or Telegram serials."""

import re
from urllib.parse import urlsplit

TONNEL_ROUTE = "tonnel-official-gift-startapp-native-id-20261017-v1"
GETGEMS_ROUTE = "getgems-collection-item-browser-verified-20261015-v1"
HOSTS = {
    "portals": {"portal-market.com", "portals.market"},
    "tonnel": {"marketplace.tonnel.network"},
    "getgems": {"getgems.io"},
}


def exact_url(value, source, native_id):
    if not isinstance(value, str) or len(value) > 1024:
        return None
    try:
        u = urlsplit(value)
        if (
            u.scheme != "https"
            or u.username
            or u.password
            or u.port not in (None, 443)
            or u.fragment
        ):
            return None
    except ValueError:
        return None
    if (
        source == "tonnel"
        and u.hostname == "t.me"
        and u.path == "/tonnel_network_bot/gift"
        and re.fullmatch(r"[1-9][0-9]{0,18}", str(native_id))
        and u.query == "startapp=" + str(native_id)
    ):
        return value
    if u.hostname not in HOSTS.get(source, set()) or u.query:
        return None
    parts = u.path.split("/")
    if str(native_id) not in parts or any(
        p.lower() in {"api", "buy", "sell", "offer", "wallet", "transfer", "execute"} for p in parts
    ):
        return None
    return value


def listing_link(row, source, native_id, collection_id=None):
    # Only explicitly listing/item URL fields; never metadata/image/auth URLs.
    for field in ("listing_url", "listingUrl", "marketplace_url", "marketplaceUrl", "url"):
        url = exact_url(row.get(field), source, native_id)
        if url:
            return url, "persisted_provider_" + field
    if source == "tonnel" and re.fullmatch(r"[1-9][0-9]{0,18}", str(native_id)):
        return "https://t.me/tonnel_network_bot/gift?startapp=" + str(native_id), TONNEL_ROUTE
    friendly = r"[EU]Q[A-Za-z0-9_-]{46}"
    if (
        source == "getgems"
        and re.fullmatch(friendly, str(native_id))
        and re.fullmatch(friendly, str(collection_id))
    ):
        return f"https://getgems.io/collection/{collection_id}/{native_id}", GETGEMS_ROUTE
    return None, "exact_listing_url_unavailable"
