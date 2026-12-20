import hashlib
import re
from decimal import Decimal
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domain import Canonical


class NotificationPolicy(Canonical):
    version: str = "shadow-notification-frequency-v1"
    minimum_decision: Literal["WATCH", "STRONG_WATCH"] = "WATCH"
    cooldown_seconds: int = 3600
    material_price_fraction: Decimal = Decimal("0.10")
    material_new_evidence: int = 5
    material_verified_prices: int = 3
    material_competition_fraction: Decimal = Decimal("0.50")
    minimum_competition_count: int = 4
    horizons: tuple[int, ...] = (3600, 21600, 86400, 259200, 604800)


class AlertSettings(BaseSettings):
    """Same local secrets pattern, isolated from core Settings and ML manifests."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    getgems_liquidity_enabled: bool = False
    flip_alerts_getgems_only: bool = False
    flip_alerts_enabled: bool = False
    flip_alerts_bot_token: SecretStr | None = Field(default=None, repr=False)
    flip_alerts_chat_id: int | None = Field(default=None, gt=0, repr=False)
    flip_alerts_min_decision: Literal["WATCH", "STRONG_WATCH"] = "WATCH"
    flip_alerts_cooldown_seconds: int = Field(default=3600, ge=60, le=604800)
    flip_alerts_outcome_updates: bool = True
    flip_alerts_send_interval_seconds: float = Field(default=2, ge=1, le=60)
    flip_alerts_poll_seconds: int = Field(default=15, ge=5, le=300)
    flip_alerts_batch_size: int = Field(default=50, ge=1, le=200)
    flip_alerts_max_sends_per_cycle: int = Field(default=3, ge=1, le=10)
    flip_alerts_max_hourly_sends: int = Field(default=12, ge=1, le=60)
    flip_alerts_max_attempts: int = Field(default=5, ge=1, le=10)
    flip_alerts_material_price_fraction: Decimal = Field(default=Decimal("0.10"), gt=0, le=1)
    flip_alerts_material_new_evidence: int = Field(default=5, ge=1, le=100)
    flip_alerts_material_verified_prices: int = Field(default=3, ge=1, le=100)
    flip_alerts_material_competition_fraction: Decimal = Field(default=Decimal("0.50"), gt=0, le=1)
    flip_alerts_smoke_test_once: bool = False

    @field_validator("flip_alerts_bot_token", "flip_alerts_chat_id", mode="before")
    @classmethod
    def empty_missing(cls, value):
        return None if value == "" else value

    @field_validator("flip_alerts_bot_token")
    @classmethod
    def valid_token(cls, value):
        if value and not re.fullmatch(
            r"[0-9]{8,12}:[A-Za-z0-9_-]{30,80}", value.get_secret_value()
        ):
            raise ValueError("invalid_bot_token_format")
        return value

    @property
    def getgems_only(self):
        return self.getgems_liquidity_enabled or self.flip_alerts_getgems_only

    @property
    def configured(self):
        return bool(self.flip_alerts_bot_token and self.flip_alerts_chat_id)

    @property
    def chat_ref(self):
        bot_id = (
            self.flip_alerts_bot_token.get_secret_value().split(":")[0]
            if self.flip_alerts_bot_token
            else "none"
        )
        return hashlib.sha256(f"{bot_id}:{self.flip_alerts_chat_id}".encode()).hexdigest()[:32]

    def policy(self):
        return NotificationPolicy(
            minimum_decision=self.flip_alerts_min_decision,
            cooldown_seconds=self.flip_alerts_cooldown_seconds,
            material_price_fraction=self.flip_alerts_material_price_fraction,
            material_new_evidence=self.flip_alerts_material_new_evidence,
            material_verified_prices=self.flip_alerts_material_verified_prices,
            material_competition_fraction=self.flip_alerts_material_competition_fraction,
        )
