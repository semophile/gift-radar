"""Telegram third-party Ed25519 validation; no bot token or private keys."""

import base64
import json
import re
import time
from urllib.parse import parse_qsl

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# https://core.telegram.org/bots/webapps#validating-data-for-third-party-use
TELEGRAM_PUBLIC_KEY = bytes.fromhex(
    "e7bf03a2fa4602af4580703d88dda5bb59f32ed8b02a56c187fe7d34caed242d"
)


class TelegramOwnerAuth:
    def __init__(self, bot_id: int, owner_id: int, max_age: int = 3600):
        if bot_id <= 0 or owner_id <= 0 or not 60 <= max_age <= 3600:
            raise ValueError("INVALID_PRESENTATION_AUTH_CONFIG")
        self.bot_id, self.owner_id, self.max_age = bot_id, owner_id, max_age

    def verify(self, raw: str, now: float | None = None) -> int:
        try:
            if not raw or len(raw) > 16384 or re.search(r"%(?![0-9a-fA-F]{2})", raw):
                raise ValueError
            pairs = parse_qsl(
                raw,
                keep_blank_values=True,
                strict_parsing=True,
                encoding="utf-8",
                errors="strict",
                max_num_fields=64,
            )
            fields = dict(pairs)
            if len(fields) != len(pairs):
                raise ValueError
            signature = fields["signature"]
            if not re.fullmatch(r"[A-Za-z0-9_-]{86}={0,2}", signature):
                raise ValueError
            data = f"{self.bot_id}:WebAppData\n" + "\n".join(
                f"{k}={v}" for k, v in sorted(pairs) if k not in ("hash", "signature")
            )
            Ed25519PublicKey.from_public_bytes(TELEGRAM_PUBLIC_KEY).verify(
                base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)),
                data.encode("utf-8"),
            )
            if not re.fullmatch(r"[0-9]{1,12}", fields["auth_date"]):
                raise ValueError
            age = (time.time() if now is None else now) - int(fields["auth_date"])
            if age < -30 or age > self.max_age:
                raise ValueError
            user = json.loads(fields["user"])
            if type(user.get("id")) is not int or user["id"] != self.owner_id:
                raise ValueError
            return user["id"]
        except (ValueError, KeyError, TypeError, AttributeError, InvalidSignature):
            raise ValueError("FORBIDDEN") from None
