"""Synthetic signatures test validation semantics, not a real Telegram smoke."""

import base64
import json
from urllib.parse import urlencode

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from presentation.server import create_app
from presentation.telegram_auth import TelegramOwnerAuth


@pytest.fixture
def signer(monkeypatch):
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    monkeypatch.setattr(
        "presentation.telegram_auth.TELEGRAM_PUBLIC_KEY", key.public_key().public_bytes_raw()
    )

    def sign(bot=123, user=456, date=10000):
        fields = {"auth_date": str(date), "user": json.dumps({"id": user}), "hash": "ignored"}
        message = f"{bot}:WebAppData\n" + "\n".join(
            f"{k}={v}" for k, v in sorted(fields.items()) if k != "hash"
        )
        fields["signature"] = (
            base64.urlsafe_b64encode(key.sign(message.encode())).decode().rstrip("=")
        )
        return urlencode(fields)

    return sign


def test_owner_and_expected_bot_with_signed_freshness(signer):
    auth = TelegramOwnerAuth(123, 456)
    assert auth.verify(signer(), now=10001) == 456
    for raw in (
        "",
        signer(bot=124),
        signer(user=457),
        signer(user=True),
        signer(date=6000),
        signer(date=10031),
        signer() + "&auth_date=10000",
        signer().replace("456", "457"),
        signer() + "&x=%GG",
    ):
        with pytest.raises(ValueError, match="FORBIDDEN"):
            auth.verify(raw, now=10000)


@pytest.mark.asyncio
async def test_signed_boundary_cors_rate_limit_and_no_metadata_leak(signer, monkeypatch):
    import presentation.telegram_auth as auth_module

    monkeypatch.setattr(auth_module.time, "time", lambda: 10001)

    class Reader:
        def __init__(self, *args):
            pass

        async def candidates(self, *args, **kwargs):
            raise AssertionError("Forbidden request reached data")

    monkeypatch.setattr("presentation.server.Reader", Reader)
    origin = "https://app123.tgcloud.ai"
    app = create_app(
        sessions=object(), telegram_auth=TelegramOwnerAuth(123, 456), allowed_origins=(origin,)
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as c:
        for raw in ("", signer(user=999), signer(date=6000)):
            r = await c.get("/ui/candidates/" + "a" * 64, headers={"X-Telegram-Init-Data": raw})
            assert r.status_code == 403 and r.json() == {"detail": "FORBIDDEN"}
        headers = {"X-Telegram-Init-Data": signer(), "Origin": origin}
        r = await c.get("/ui/status", headers=headers)
        assert r.status_code == 200
        assert r.headers["access-control-allow-origin"] == origin
        assert (await c.post("/ui/status", headers=headers)).status_code == 403
        assert (await c.get("/", headers=headers)).status_code == 403
        r = await c.options(
            "/ui/status",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Telegram-Init-Data",
            },
        )
        assert r.status_code == 200
        r = await c.options(
            "/ui/status",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
        )
        assert r.status_code == 400
        for _ in range(59):
            assert (await c.get("/ui/status", headers=headers)).status_code == 200
        assert (await c.get("/ui/status", headers=headers)).status_code == 429
