import pytest

from app.config import Settings
from app.getgems_probe import probe


@pytest.mark.parametrize("success", [True, False, None])
async def test_access_requires_explicit_success_and_never_uses_owner_as_nft(monkeypatch, success):
    paths = []

    class FakeApi:
        def __init__(self, key):
            pass

        async def read(self, path):
            paths.append(path)
            return {
                "status": "OK",
                "payload": {
                    "success": success,
                    "response": {
                        "items": [{"ownerAddress": "EQ" + "a" * 46}],
                        "cursor": "public-cursor",
                    },
                },
            }

        async def close(self):
            pass

    async def no_sleep(seconds):
        pass

    monkeypatch.setattr("app.getgems_probe.ReadApi", FakeApi)
    monkeypatch.setattr("app.getgems_probe.asyncio.sleep", no_sleep)
    result = await probe(Settings(_env_file=None))
    assert len(paths) == 3
    assert result["nft_history"] == "NOT_PROBED_NO_VERIFIED_NFT_ADDRESS"
    expected = (
        "READ_API_ACCESS_VERIFIED_RESEARCH_PENDING"
        if success is True
        else "READ_API_ACCESS_BLOCKED"
    )
    assert result["status"] == expected
    assert result["special_gift_api_used"] is False
    assert "ownerAddress" not in str(result)
