"""Double-booking under real contention: separate connections to an on-disk SQLite file."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy.exc import IntegrityError

from scheduling_api.db import Base, create_engine, create_sessionmaker
from scheduling_api.models import SlotClaim
from scheduling_api.seed import seed_if_empty
from scheduling_api.service import BookingService, ClinicPolicy
from tests.scheduling_api.conftest import NOW, TUESDAY, FrozenClock, booking_body, make_settings

ATTEMPTS = 12


async def test_concurrent_requests_for_one_provider_slot_yield_one_booking(
    file_db_client: httpx.AsyncClient,
) -> None:
    responses = await asyncio.gather(
        *(
            file_db_client.post(
                "/v1/bookings",
                json=booking_body(provider_id="lee", patient_name=f"Caller {i}"),
            )
            for i in range(ATTEMPTS)
        )
    )

    statuses = Counter(response.status_code for response in responses)
    assert statuses == {201: 1, 409: ATTEMPTS - 1}


async def test_concurrent_requests_without_provider_fill_each_free_provider_once(
    file_db_client: httpx.AsyncClient,
) -> None:
    responses = await asyncio.gather(
        *(
            file_db_client.post("/v1/bookings", json=booking_body(patient_name=f"Caller {i}"))
            for i in range(ATTEMPTS)
        )
    )

    created = [r.json()["provider"]["id"] for r in responses if r.status_code == 201]
    assert sorted(created) == ["lee", "ortiz"]  # both hygienists, once each
    assert all(r.status_code in (201, 409) for r in responses)


async def test_concurrent_retries_with_one_idempotency_key_create_one_booking(
    file_db_client: httpx.AsyncClient,
) -> None:
    headers = {"Idempotency-Key": "same-key"}
    responses = await asyncio.gather(
        *(
            file_db_client.post("/v1/bookings", json=booking_body(), headers=headers)
            for _ in range(ATTEMPTS)
        )
    )

    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["id"] for r in responses}) == 1


async def test_reschedule_racing_a_new_booking_for_the_same_slot(
    file_db_client: httpx.AsyncClient,
) -> None:
    existing = await file_db_client.post("/v1/bookings", json=booking_body(provider_id="lee"))
    target = f"{TUESDAY}T14:00:00-05:00"

    move, create = await asyncio.gather(
        file_db_client.post(
            f"/v1/bookings/{existing.json()['id']}/reschedule",
            json={"start": target, "provider_id": "lee"},
        ),
        file_db_client.post("/v1/bookings", json=booking_body(provider_id="lee", start=target)),
    )

    assert sorted([move.status_code, create.status_code]) == [200, 409]


async def test_database_rejects_overlapping_claims_even_if_app_checks_are_bypassed() -> None:
    settings = make_settings()
    engine = create_engine(settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessionmaker = create_sessionmaker(engine)
    async with sessionmaker() as session, session.begin():
        await seed_if_empty(session)
    service = BookingService(sessionmaker, ClinicPolicy.from_settings(settings), FrozenClock(NOW))
    booking, _ = await service.create_booking(
        service_id="cleaning",
        start=datetime(2026, 12, 8, 14, 0, tzinfo=UTC),
        patient_name="Alex Rivera",
        patient_phone="+14165550142",
        provider_id="lee",
    )

    with pytest.raises(IntegrityError):
        async with sessionmaker() as session, session.begin():
            session.add(
                SlotClaim(
                    provider_id="lee",
                    slot_start=datetime(2026, 12, 8, 14, 15, tzinfo=UTC),
                    booking_id=booking.id,
                )
            )
    await engine.dispose()
