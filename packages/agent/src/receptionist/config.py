from __future__ import annotations

from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class AgentSettings(BaseSettings):
    """Agent configuration from the environment (and `.env` when present).

    Provider credentials (ANTHROPIC_API_KEY, DEEPGRAM_API_KEY, CARTESIA_API_KEY,
    LIVEKIT_*) are read by the SDKs and plugins themselves and deliberately not
    duplicated here.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Language model
    llm_model: str = "claude-opus-5-5"
    llm_effort: Effort | None = Field(
        default="low",
        description="Sent as output_config.effort. Lower effort means less thinking and a "
        "faster first token, which matters most for voice.",
    )
    llm_max_tokens: int = Field(default=4096, ge=256)
    llm_prompt_caching: bool = True

    # Speech
    stt_model: str = "nova-3"
    stt_language: str = "en-US"
    tts_model: str = "sonic-3"
    tts_voice: str | None = None
    turn_detector: Literal["v1-mini", "v1"] = Field(
        default="v1-mini",
        description="v1-mini runs in-process and works with a self-hosted LiveKit server; "
        "v1 is served by LiveKit Cloud Inference.",
    )
    noise_cancellation: bool = False
    preemptive_generation: bool = True

    # Scheduling API
    scheduling_api_url: str = "http://localhost:8000"
    scheduling_api_timeout_seconds: float = Field(default=2.5, gt=0)
    scheduling_api_deadline_seconds: float = Field(default=6.0, gt=0)
    scheduling_api_max_retries: int = Field(default=2, ge=0, le=5)

    # Clinic fallbacks, used only if the scheduling API is unreachable at call start
    clinic_name: str = "Maple Street Dental"
    clinic_timezone: str = "America/Toronto"

    tool_filler_delay_seconds: float = Field(default=1.5, ge=0)

    @field_validator("clinic_timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown IANA timezone: {value!r}") from exc
        return value

    @field_validator("llm_effort", mode="before")
    @classmethod
    def _blank_effort_means_unset(cls, value: object) -> object:
        return None if value in ("", "none", "default") else value
