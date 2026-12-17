from functools import lru_cache
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg://sirius:sirius@127.0.0.1:5432/sirius_capital"
    upstox_access_token: SecretStr | None = None
    data_objects_dir: Path = Path("data/objects")
    data_reports_dir: Path = Path("data/reports")
    nse_report_imports_dir: Path = Path("data/imports/nse")
    nse_market_cap_max_age_days: int = 7
    egress_profile_id: str = "direct-default"
    market_data_provider_order: str = "upstox"
    circuit_breaker_failure_threshold: int = 5
    circuit_breaker_window_seconds: int = 300
    circuit_breaker_cooldown_seconds: int = 300
    circuit_breaker_probe_seconds: int = 120
    nse_request_lease_seconds: int = 120
    universe_max_batch_size: int = 100
    daily_collection_enabled: bool = True
    daily_collection_time: str = "19:00"
    daily_collection_timezone: str = "Asia/Kolkata"
    daily_collection_pilot_isins: str = "INE009A01021,INE040A01034,INE044A01036,INE397D01024,INE733E01010"
    daily_initial_candle_sessions: int = 250
    daily_instrument_master_refresh_days: int = 1
    daily_corporate_action_refresh_days: int = 7
    daily_quarterly_refresh_days: int = 45
    daily_annual_refresh_days: int = 180
    daily_profile_refresh_days: int = 30
    daily_shareholding_refresh_days: int = 90
    daily_worker_poll_seconds: int = 15

    @field_validator("upstox_access_token", mode="before")
    @classmethod
    def empty_token_is_missing(cls, value):
        return None if value == "" else value

    @field_validator("universe_max_batch_size")
    @classmethod
    def bounded_universe_batch(cls, value):
        if not 1 <= value <= 500:
            raise ValueError("universe_max_batch_size must be between 1 and 500")
        return value

    @field_validator("nse_market_cap_max_age_days")
    @classmethod
    def bounded_market_cap_age(cls, value):
        if not 0 <= value <= 31:
            raise ValueError("nse_market_cap_max_age_days must be between 0 and 31")
        return value

    @field_validator("daily_collection_time")
    @classmethod
    def valid_daily_collection_time(cls, value):
        if not isinstance(value, str) or re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) is None:
            raise ValueError("daily_collection_time must use 24-hour HH:MM format")
        return value

    @field_validator("daily_collection_timezone")
    @classmethod
    def valid_daily_collection_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (TypeError, ZoneInfoNotFoundError) as exc:
            raise ValueError("daily_collection_timezone must name a valid IANA timezone") from exc
        return value

    @field_validator("daily_collection_pilot_isins")
    @classmethod
    def valid_daily_pilot_isins(cls, value):
        isins = [item.strip().upper() for item in value.split(",") if item.strip()]
        if not isins or len(isins) != len(set(isins)) or any(re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", item) is None for item in isins):
            raise ValueError("daily_collection_pilot_isins must be a comma-separated unique ISIN list")
        return ",".join(isins)

    @field_validator(
        "daily_initial_candle_sessions",
        "daily_instrument_master_refresh_days", "daily_corporate_action_refresh_days",
        "daily_quarterly_refresh_days", "daily_annual_refresh_days",
        "daily_profile_refresh_days", "daily_shareholding_refresh_days",
        "daily_worker_poll_seconds",
    )
    @classmethod
    def bounded_daily_policy(cls, value, info):
        maximum = 300 if info.field_name == "daily_initial_candle_sessions" else 86400
        if not 1 <= value <= maximum:
            raise ValueError(f"{info.field_name} must be between 1 and {maximum}")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
