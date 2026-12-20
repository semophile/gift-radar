"""Strict Bot API allowlist. The token exists only in this client's HTTPS URL."""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from app.adapters.gift_imagery import image_url
from app.alerts.config import AlertSettings

METHODS = {
    "getMe": set(),
    "getWebhookInfo": set(),
    "getUpdates": {"offset", "limit", "timeout", "allowed_updates"},
    "sendMessage": {"chat_id", "text", "reply_markup", "reply_parameters", "link_preview_options"},
    "sendPhoto": {"chat_id", "photo", "caption", "reply_markup", "reply_parameters"},
    "answerCallbackQuery": {"callback_query_id", "text"},
}
SENDS = frozenset(("sendMessage", "sendPhoto"))


@dataclass(frozen=True)
class BotResult:
    status: Literal["OK", "RETRY", "BLOCKED", "UNKNOWN"]
    code: str = "OK"
    result: Any = None
    retry_after: int = 0


class BotApi:
    def __init__(self, cfg: AlertSettings, *, transport=None, interval: float | None = None):
        # httpx INFO request logs contain the path. Never enable those for a token-in-URL API.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        self.cfg = cfg
        self._token = cfg.flip_alerts_bot_token
        self.interval = cfg.flip_alerts_send_interval_seconds if interval is None else interval
        self.lock = asyncio.Lock()
        self.last_started = 0.0
        self.cooldown_until = 0.0
        self.client = httpx.AsyncClient(
            timeout=30,
            trust_env=False,
            follow_redirects=False,
            transport=transport,
            limits=httpx.Limits(max_connections=4),
        )

    async def close(self):
        await self.client.aclose()

    async def request(self, method: str, payload: dict | None = None) -> BotResult:
        payload = payload or {}
        if method not in METHODS or set(payload) - METHODS[method]:
            return BotResult("BLOCKED", "BOT_METHOD_DENIED")
        if not self.cfg.configured:
            return BotResult("BLOCKED", "BOT_NOT_CONFIGURED")
        if method == "getUpdates" and (
            type(payload.get("offset", 0)) is not int
            or not 1 <= payload.get("limit", 1) <= 50
            or not 0 <= payload.get("timeout", 0) <= 20
            or payload.get("allowed_updates") != ["message", "callback_query"]
        ):
            return BotResult("BLOCKED", "BOT_POLL_PARAMETERS_DENIED")
        if method in SENDS:
            if (
                type(payload.get("chat_id")) is not int
                or payload["chat_id"] != self.cfg.flip_alerts_chat_id
            ):
                return BotResult("BLOCKED", "BOT_CHAT_DENIED")
            if method == "sendPhoto":
                try:
                    image_url(payload.get("photo"))
                except ValueError:
                    return BotResult("BLOCKED", "BOT_PHOTO_ORIGIN_DENIED")
            if (
                len(str(payload.get("caption", ""))) > 1024
                or len(str(payload.get("text", ""))) > 4000
            ):
                return BotResult("BLOCKED", "BOT_MESSAGE_TOO_LONG")
            reply = payload.get("reply_parameters", {})
            if set(reply) - {"message_id", "allow_sending_without_reply"}:
                return BotResult("BLOCKED", "BOT_REPLY_CHAT_DENIED")
        token = self._token.get_secret_value() if self._token else ""
        if token and token in json.dumps(payload, ensure_ascii=False):
            return BotResult("BLOCKED", "BOT_SECRET_IN_PAYLOAD")
        async with self.lock:
            delay = max(
                self.last_started + self.interval - time.monotonic(),
                self.cooldown_until - time.time(),
                0,
            )
            if delay:
                await asyncio.sleep(delay)
            self.last_started = time.monotonic()
        try:
            async with self.client.stream(
                "POST", "https://api.telegram.org/bot" + token + "/" + method, json=payload
            ) as response:
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > 1_000_000:
                        return BotResult(
                            "UNKNOWN" if method in SENDS else "RETRY", "BOT_RESPONSE_CAPACITY"
                        )
                try:
                    body = json.loads(content)
                except (ValueError, UnicodeError):
                    return BotResult(
                        "UNKNOWN" if method in SENDS else "RETRY", "BOT_RESPONSE_UNAVAILABLE"
                    )
                if not isinstance(body, dict):
                    return BotResult("UNKNOWN", "BOT_RESPONSE_CONTRACT")
                if response.status_code == 200 and body.get("ok") is True:
                    result = body.get("result")
                    if method in SENDS and (
                        not isinstance(result, dict)
                        or type(result.get("message_id")) is not int
                        or result["message_id"] <= 0
                    ):
                        return BotResult("UNKNOWN", "BOT_MESSAGE_ID_UNKNOWN")
                    return BotResult("OK", result=result)
                code = body.get("error_code", response.status_code)
                if code == 429:
                    parameters = body.get("parameters")
                    retry = (
                        parameters.get("retry_after", 60) if isinstance(parameters, dict) else 60
                    )
                    retry = retry if type(retry) is int and 1 <= retry <= 86400 else 60
                    self.cooldown_until = max(self.cooldown_until, time.time() + retry)
                    return BotResult("RETRY", "BOT_RATE_LIMITED", retry_after=retry)
                if code == 401:
                    return BotResult("BLOCKED", "BOT_AUTH_REJECTED")
                if code in (400, 403):
                    description = str(body.get("description", "")).lower()
                    chat_block = code == 403 or "chat not found" in description
                    return BotResult(
                        "BLOCKED", "BOT_CHAT_NOT_READY" if chat_block else "BOT_REQUEST_REJECTED"
                    )
                if code == 409:
                    return BotResult("BLOCKED", "BOT_POLLING_CONFLICT")
                if body.get("ok") is False and type(code) is int and code >= 500:
                    return BotResult("RETRY", "BOT_SERVER_UNAVAILABLE")
                return BotResult(
                    "UNKNOWN" if method in SENDS else "RETRY", "BOT_RESPONSE_UNAVAILABLE"
                )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            return BotResult("RETRY", "BOT_CONNECT_UNAVAILABLE")
        except httpx.HTTPError:
            # Bot API has no send idempotency key. An accepted message may have lost its reply.
            return BotResult("UNKNOWN" if method in SENDS else "RETRY", "BOT_DELIVERY_UNCERTAIN")
