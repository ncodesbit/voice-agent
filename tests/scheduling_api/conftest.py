from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from scheduling_api.app import create_app
from scheduling_api.config import Settings

# Monday 7 December 2026, 10:00 in Toronto (EST, UTC-5).
NOW = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
TUESDAY = "2026-12-08"
PHONE = "(416) 555-0142"  # 555-01xx numbers are reserved for fiction
PHONE_E164 = "+14165550142"


class FrozenClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


def make_settings(database_url: str = "sqlite+aiosqlite://", **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": database_url,
        "clinic_timezone": "America/Toronto",
        "slot_minutes": 15,
        "buffer_minutes": 10,
        "min_notice_minutes": 60,
        "booking_horizon_days": 90,
        **overrides,
    }
    return Settings(_env_file=None, **values)


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock(NOW)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
async def client(settings: Settings, clock: FrozenClock) -> AsyncIterator[httpx.AsyncClient]:
    async with _client_for(settings, clock) as http:
        yield http


@pytest.fixture
async def file_db_client(tmp_path: Path, clock: FrozenClock) -> AsyncIterator[httpx.AsyncClient]:
    """A client backed by an on-disk database, so concurrent requests use separate
    connections and really contend for SQLite's write lock."""
    settings = make_settings(f"sqlite+aiosqlite:///{tmp_path / 'scheduling.db'}")
    async with _client_for(settings, clock) as http:
        yield http


@asynccontextmanager
async def _client_for(settings: Settings, clock: FrozenClock) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, clock=clock)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://test") as http,
    ):
        yield http


def booking_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "service_id": "cleaning",
        "start": f"{TUESDAY}T09:00:00-05:00",
        "patient_name": "Alex Rivera",
        "patient_phone": PHONE,
    }
    body.update(overrides)
    return {key: value for key, value in body.items() if value is not None}
