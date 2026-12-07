from __future__ import annotations

from functools import cached_property
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from the environment (and `.env` when present)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./scheduling.db"
    seed_demo_data: bool = True

    clinic_name: str = "Maple Street Dental"
    clinic_timezone: str = "America/Toronto"
    slot_minutes: int = Field(default=15, ge=5, le=60)
    buffer_minutes: int = Field(default=10, ge=0, le=60)
    min_notice_minutes: int = Field(default=60, ge=0)
    booking_horizon_days: int = Field(default=90, ge=1, le=365)

    api_host: str = "127.0.0.1"
    api_port: int = 8000
    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"

    @field_validator("clinic_timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown IANA timezone: {value!r}") from exc
        return value

    @field_validator("slot_minutes")
    @classmethod
    def _divides_hour(cls, value: int) -> int:
        if 60 % value != 0:
            raise ValueError("slot_minutes must divide 60 evenly")
        return value

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.clinic_timezone)
