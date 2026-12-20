from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class MarketScope(BaseModel):
    """Operator-verified mapping; display name is a query label, never the key."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    collection_id: str = Field(pattern=r"^[1-9][0-9]*$", max_length=64)
    source_collection_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    mapping_evidence: str = Field(min_length=1, max_length=512)
    telegram_slug_prefix: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9]{0,63}$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    app_mode: Literal["paper"] = "paper"
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://gift:gift_local_only@localhost:54329/gift_radar"
    )
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:63799/0")
    redis_enabled: bool = True
    telegram_enabled: bool = False
    telegram_api_id: int | None = None
    telegram_api_hash: SecretStr | None = None
    telegram_session_string: SecretStr | None = None
    telegram_collection_ids: list[int] = Field(default_factory=list)
    portals_enabled: bool = False
    portals_auth_token: SecretStr | None = None
    portals_collections: list[MarketScope] = Field(default_factory=list)
    tonnel_enabled: bool = False
    tonnel_auth_data: SecretStr | None = None
    # Credentials never enable collection without the explicit read-only feature flag.
    getgems_api_key: SecretStr | None = Field(default=None, repr=False)
    getgems_enabled: bool = False
    getgems_liquidity_enabled: bool = False
    getgems_liquidity_shadow_enabled: bool = False
    getgems_history_overlap_seconds: int = Field(default=60, ge=1, le=3600)
    getgems_liquidity_interval_seconds: int = Field(default=60, ge=30, le=3600)
    getgems_liquidity_policy: dict = Field(default_factory=dict)
    getgems_collections: list[MarketScope] = Field(default_factory=list)
    getgems_pages_per_scope: int = Field(default=2, ge=1, le=10)
    getgems_evidence_interval_seconds: int = Field(default=60, ge=60, le=86400)
    getgems_history_lookback_days: int = Field(default=7, ge=1, le=90)
    tonnel_collections: list[MarketScope] = Field(default_factory=list)
    http_max_response_bytes: int = Field(default=2_000_000, ge=1024, le=20_000_000)
    collect_interval_seconds: float = Field(default=300, ge=1)
    request_timeout_seconds: float = Field(default=30, gt=0)
    request_interval_seconds: float = Field(default=1, ge=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    max_pages: int = Field(default=100, ge=1)
    page_size: int = Field(default=100, ge=1, le=100)
    collectors_enabled: bool = True
    analytics_stale_seconds: int = Field(default=900, ge=1, le=86400)
    analytics_max_skew_seconds: int = Field(default=300, ge=1, le=86400)
    analytics_min_comparables: int = Field(default=3, ge=2, le=100)
    analytics_max_rows: int = Field(default=50_000, ge=1, le=100_000)
    analytics_timeout_seconds: float = Field(default=30, gt=0, le=120)
    simulation_read_max_runs: int = Field(default=10, ge=1, le=50)
    simulation_max_artifact_bytes: int = Field(default=2_000_000, ge=1024, le=20_000_000)
    discovery_enabled: bool = False
    discovery_interval_seconds: float = Field(default=86400, ge=3600)
    discovery_max_new_scopes: int = Field(default=4, ge=1, le=20)
    discovery_pages: int = Field(default=5, ge=1, le=20)
    use_verified_db_scopes: bool = False
    collector_heartbeat_seconds: float = Field(default=15, ge=1, le=60)
    research_max_rows: int = Field(default=30000, ge=100, le=100000)
    research_max_artifact_bytes: int = Field(default=4_000_000, ge=1024, le=20_000_000)
    learning_enabled: bool = False
    learning_poll_seconds: float = Field(default=60, ge=10, le=3600)
    learning_forecast_seconds: int = Field(default=3600, ge=60, le=86400)
    learning_train_seconds: int = Field(default=21600, ge=3600, le=7 * 86400)
    learning_max_history_rows: int = Field(default=200000, ge=100, le=1000000)
    # Independent on-chain research, never a marketplace or execution client.
    tonapi_enabled: bool = False
    tonapi_api_key: SecretStr | None = Field(default=None, repr=False)
    tonapi_network: Literal["mainnet", "testnet"] = "mainnet"
    tonapi_base_url: str = "https://tonapi.io"
    tonapi_mode: Literal["shadow"] = "shadow"
    tonapi_rps_limit: float = Field(default=0.2, gt=0, le=10)
    tonapi_request_timeout: float = Field(default=10, gt=0, le=30)
    tonapi_max_concurrency: int = Field(default=1, ge=1, le=4)
    tonapi_hourly_request_budget: int = Field(default=30, ge=1, le=36000)
    tonapi_max_candidates: int = Field(default=5, ge=1, le=20)
    tonapi_poll_seconds: int = Field(default=300, ge=60, le=3600)
    tonapi_lookback_days: int = Field(default=2, ge=1, le=7)

    @model_validator(mode="after")
    def tonapi_origin(self):
        expected = (
            "https://tonapi.io" if self.tonapi_network == "mainnet" else "https://testnet.tonapi.io"
        )
        if self.tonapi_base_url != expected:
            raise ValueError("tonapi_network_origin_mismatch")
        return self

    flip_research_enabled: bool = False
    flip_research_interval_seconds: int = Field(default=300, ge=300, le=86400)
    flip_visual_enabled: bool = False
    sales_research_enabled: bool = True
    sales_research_interval_seconds: int = Field(default=3600, ge=300, le=604800)
    sales_research_max_scopes: int = Field(default=12, ge=1, le=50)
    sales_research_max_artifact_bytes: int = Field(default=2_000_000, ge=1024, le=10_000_000)
    fragment_research_enabled: bool = True
    fragment_research_interval_seconds: int = Field(default=3600, ge=900, le=604800)
    # Enrichment shares the existing Telegram connection; it never scans listings.
    telegram_value_info_enabled: bool = True
    telegram_value_info_initial_repeat: bool = False
    telegram_value_info_interval_seconds: int = Field(default=3600, ge=300, le=86400)
    telegram_value_info_batch_size: int = Field(default=20, ge=1, le=100)
    telegram_value_info_request_gap_seconds: float = Field(default=2, ge=1, le=60)
    telegram_value_info_hourly_rpc_budget: int = Field(default=20, ge=1, le=1000)
    telegram_value_info_watch_seconds: int = Field(default=300, ge=60, le=3600)
    telegram_value_info_bootstrap_candidates: int = Field(default=2000, ge=20, le=10000)
    telegram_value_info_high_quota: int = Field(default=2, ge=1, le=20)
    telegram_value_info_repeat_quota: int = Field(default=1, ge=1, le=20)
    telegram_value_info_explore_quota: int = Field(default=1, ge=1, le=20)
    telegram_value_info_repeat_seconds: int = Field(default=3600, ge=300, le=86400)
    telegram_value_info_priority_decay_seconds: int = Field(default=3600, ge=300, le=86400)
    telegram_value_info_comparable_quality_min: float = Field(default=0.05, gt=0, le=1)
    identity_reconcile_seconds: int = Field(default=300, ge=60, le=86400)
    identity_max_rows: int = Field(default=50000, ge=100, le=100000)
    coverage_baseline_target_fraction: float = Field(default=0.1, gt=0, le=1)
    coverage_repeat_target_fraction: float = Field(default=0.05, gt=0, le=1)
    coverage_high_priority_target_fraction: float = Field(default=0.9, gt=0, le=1)

    @model_validator(mode="after")
    def unique_scopes(self):
        for scopes in (self.portals_collections, self.tonnel_collections, self.getgems_collections):
            for field in ("collection_id", "source_collection_id", "name"):
                values = [getattr(scope, field) for scope in scopes]
                if len(values) != len(set(values)):
                    raise ValueError(f"Duplicate market scope {field}")
        return self

    def collection_ids(self, source: str) -> list[str]:
        if source == "telegram":
            return [str(value) for value in self.telegram_collection_ids]
        return [scope.collection_id for scope in self.market_scopes(source)]

    def market_scopes(self, source: str) -> list[MarketScope]:
        if source == "portals":
            return self.portals_collections
        if source == "tonnel":
            return self.tonnel_collections
        if source == "getgems":
            return self.getgems_collections
        return []

    @field_validator("telegram_api_id", mode="before")
    @classmethod
    def empty_id(cls, value):
        return None if value == "" else value

    @property
    def telegram_configured(self) -> bool:
        return bool(
            self.telegram_enabled
            and self.telegram_api_id
            and self.telegram_api_hash
            and self.telegram_api_hash.get_secret_value()
            and self.telegram_session_string
            and self.telegram_session_string.get_secret_value()
        )
