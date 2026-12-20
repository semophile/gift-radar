"""Bridge authorization must precede all presentation reads."""

import httpx
import pytest

from presentation.server import create_app


@pytest.mark.asyncio
async def test_bridge_secret_and_read_only_boundary(monkeypatch):
    class Reader:
        def __init__(self, *args):
            pass

        async def candidates(self, *args, **kwargs):
            raise AssertionError("Unauthorized request reached database")

    monkeypatch.setattr("presentation.server.Reader", Reader)
    app = create_app(sessions=object(), bridge_token="a" * 48)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        for headers in ({}, {"X-Radar-Bridge-Token": "wrong"}):
            r = await client.get("/ui/candidates/" + "a" * 64, headers=headers)
            assert r.status_code == 403
            assert r.json() == {"detail": "FORBIDDEN"}
        headers = {"X-Radar-Bridge-Token": "a" * 48}
        assert (await client.get("/ui/status", headers=headers)).status_code == 200
        assert (await client.get("/", headers=headers)).status_code == 403
        assert (await client.post("/ui/status", headers=headers)).status_code == 403
        assert (await client.get("/ui/status?token=" + "a" * 48)).status_code == 403
