"""Demo data for Maple Street Dental, a fictional clinic. All names are invented."""

from __future__ import annotations

from datetime import time
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scheduling_api.models import OpeningHours, Provider, Service


class ServiceSeed(NamedTuple):
    id: str
    name: str
    duration_minutes: int
    description: str


class ProviderSeed(NamedTuple):
    id: str
    name: str
    title: str
    service_ids: tuple[str, ...]


SERVICES = (
    ServiceSeed("cleaning", "Cleaning", 30, "Routine scale and polish with a dental hygienist."),
    ServiceSeed("checkup", "Check-up", 45, "Exam with the dentist, including X-rays if due."),
    ServiceSeed("whitening", "Whitening", 60, "In-chair teeth whitening."),
)

PROVIDERS = (
    ProviderSeed("hale", "Dr. Robin Hale", "Dentist", ("checkup", "whitening")),
    ProviderSeed("ortiz", "Sam Ortiz", "Dental hygienist", ("cleaning", "whitening")),
    ProviderSeed("lee", "Jordan Lee", "Dental hygienist", ("cleaning",)),
)

_WEEKDAY = ((time(9), time(12)), (time(13), time(17)))
_LATE = ((time(9), time(12)), (time(13), time(19)))

OPENING_HOURS: dict[int, tuple[tuple[time, time], ...]] = {
    0: _WEEKDAY,  # Monday
    1: _WEEKDAY,
    2: _WEEKDAY,
    3: _LATE,  # Thursday evening clinic
    4: _WEEKDAY,
    5: ((time(9), time(13)),),  # Saturday morning; Sunday closed
}


async def seed_if_empty(session: AsyncSession) -> bool:
    """Insert the demo clinic if the database has no services yet. Returns True if seeded."""
    if await session.scalar(select(func.count()).select_from(Service)):
        return False

    services = {seed.id: Service(**seed._asdict()) for seed in SERVICES}
    session.add_all(services.values())
    for seed in PROVIDERS:
        session.add(
            Provider(
                id=seed.id,
                name=seed.name,
                title=seed.title,
                services=[services[service_id] for service_id in seed.service_ids],
            )
        )
    for weekday, intervals in OPENING_HOURS.items():
        for opens_at, closes_at in intervals:
            session.add(OpeningHours(weekday=weekday, opens_at=opens_at, closes_at=closes_at))
    await session.flush()
    return True
