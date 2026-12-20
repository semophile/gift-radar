"""Explicit ordinary ReadApi access probe; never starts collectors or integrations."""

import asyncio
import json
from pathlib import Path

from app.adapters.getgems_read import ADDRESS, ReadApi
from app.config import Settings
from app.domain import utcnow


async def probe(cfg: Settings) -> dict:
    client = ReadApi(cfg.getgems_api_key)
    result: dict = {
        "checked_at": utcnow().isoformat(),
        "live_integration": False,
        "special_gift_api_used": False,
        "write_requests": 0,
        "endpoints": [],
    }
    address = None
    try:
        for path in (
            "/v1/gifts/collections",
            "/v1/nfts/history/gifts",
            "/v1/nfts/offchain/on-sale/gifts",
        ):
            response = await client.read(path)
            payload = response.pop("payload", None)
            items = []
            if isinstance(payload, dict):
                data = payload.get("response")
                if isinstance(data, dict):
                    items = data.get("items", [])
                    response["cursor_present"] = bool(data.get("cursor"))
                elif isinstance(data, list):
                    items = data
                response["api_success"] = payload.get("success")
            response["items_received"] = len(items) if isinstance(items, list) else None
            result["endpoints"].append(response)
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                nft = item.get("nft")
                candidate = item.get("nftAddress") or (
                    nft.get("address") if isinstance(nft, dict) else None
                )
                # Owner/collection addresses must never substitute for an NFT address.
                if isinstance(candidate, str) and ADDRESS.fullmatch(candidate):
                    address = candidate
            if response["status"] == "AUTH_KEY_REQUIRED":
                result["status"] = "BLOCKED_API_KEY_REQUIRED"
                return result
            await asyncio.sleep(1)
        if address:
            response = await client.read("/v1/nft/history/" + address)
            payload = response.pop("payload", None)
            response["api_success"] = payload.get("success") if isinstance(payload, dict) else None
            result["endpoints"].append(response)
        else:
            result["nft_history"] = "NOT_PROBED_NO_VERIFIED_NFT_ADDRESS"
        result["status"] = (
            "READ_API_ACCESS_VERIFIED_RESEARCH_PENDING"
            if all(
                e["status"] == "OK" and e.get("api_success") is True for e in result["endpoints"]
            )
            else "READ_API_ACCESS_BLOCKED"
        )
        result["special_access_requirement"] = "NOT_INFERRED_FROM_401_OR_403"
        return result
    finally:
        await client.close()


def main():
    result = asyncio.run(probe(Settings()))
    Path(".local-runtime").mkdir(exist_ok=True)
    Path(".local-runtime/getgems-access-check.json").write_text(json.dumps(result, indent=2))
    print(
        json.dumps(
            {
                "status": result["status"],
                "live_integration": False,
                "report": ".local-runtime/getgems-access-check.json",
            }
        )
    )


if __name__ == "__main__":
    main()
