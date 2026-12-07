from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

from tests.scheduling_api.conftest import TUESDAY, FrozenClock, booking_body


async def availability(
    client: httpx.AsyncClient, *, expect: int = 200, **params: str
) -> dict[str, Any]:
    response = await client.get("/v1/availability", params=params)
    assert response.status_code == expect, response.text
    body: dict[str, Any] = response.json()
    return body


def local_times(body: dict[str, Any]) -> list[str]:
    return [slot["start"][11:16] for slot in body["slots"]]


async def test_regular_day_lists_every_grid_slot_with_free_providers(
    client: httpx.AsyncClient,
) -> None:
    body = await availability(client, service_id="cleaning", date=TUESDAY)

    assert body["is_open"] is True
    assert body["timezone"] == "America/Toronto"
    assert body["service"]["duration_minutes"] == 30
    assert len(body["slots"]) == 26
    first = body["slots"][0]
    assert first == {
        "start": "2026-12-08T09:00:00-05:00",
        "end": "2026-12-08T09:30:00-05:00",
        "provider_ids": ["lee", "ortiz"],
    }


async def test_closed_day_reports_closed_with_no_slots(client: httpx.AsyncClient) -> None:
    body = await availability(client, service_id="cleaning", date="2026-12-13")  # Sunday

    assert body == {**body, "is_open": False, "slots": []}


async def test_end_of_day_and_lunch_boundaries(client: httpx.AsyncClient) -> None:
    times = local_times(await availability(client, service_id="whitening", date=TUESDAY))

    assert "11:00" in times
    assert "11:15" not in times
    assert times[-1] == "16:00"


async def test_late_clinic_day_extends_afternoon(client: httpx.AsyncClient) -> None:
    times = local_times(await availability(client, service_id="checkup", date="2026-12-10"))

    assert times[-1] == "18:15"  # Thursday closes at 19:00; 45-minute check-up


async def test_today_respects_minimum_notice(client: httpx.AsyncClient) -> None:
    # The clock reads 10:00 on Monday 7 December, and bookings need 60 minutes' notice.
    times = local_times(await availability(client, service_id="cleaning", date="2026-12-07"))

    assert times[:3] == ["11:00", "11:15", "11:30"]


async def test_buffer_blocks_following_slots_for_that_provider(
    client: httpx.AsyncClient,
) -> None:
    created = await client.post("/v1/bookings", json=booking_body(provider_id="lee"))
    assert created.status_code == 201

    lee = local_times(
        await availability(client, service_id="cleaning", date=TUESDAY, provider_id="lee")
    )
    assert lee[:2] == ["09:45", "10:00"]  # 09:00 + 30 min + 10 min buffer, rounded up

    everyone = await availability(client, service_id="cleaning", date=TUESDAY)
    assert everyone["slots"][0]["provider_ids"] == ["ortiz"]


async def test_overlapping_booking_blocks_longer_service_before_it(
    client: httpx.AsyncClient,
) -> None:
    checkup = booking_body(service_id="checkup", start=f"{TUESDAY}T10:00:00-05:00")
    assert (await client.post("/v1/bookings", json=checkup)).status_code == 201

    morning = [
        t
        for t in local_times(
            await availability(client, service_id="whitening", date=TUESDAY, provider_id="hale")
        )
        if t < "12:00"
    ]
    # 09:00 whitening would end at 10:00 and its buffer would overlap the 10:00 check-up.
    assert morning == ["11:00"]


async def test_dst_change_moves_utc_offset_not_local_hours(
    client: httpx.AsyncClient, clock: FrozenClock
) -> None:
    clock.now = datetime(2026, 3, 2, 15, 0, tzinfo=UTC)

    friday = await availability(client, service_id="cleaning", date="2026-03-06")
    monday = await availability(client, service_id="cleaning", date="2026-03-09")

    assert friday["slots"][0]["start"] == "2026-03-06T09:00:00-05:00"
    assert monday["slots"][0]["start"] == "2026-03-09T09:00:00-04:00"
    assert len(friday["slots"]) == len(monday["slots"])


async def test_rejects_past_and_far_future_dates(client: httpx.AsyncClient) -> None:
    past = await availability(client, expect=422, service_id="cleaning", date="2026-12-06")
    future = await availability(client, expect=422, service_id="cleaning", date="2027-06-01")

    assert past["error"]["code"] == "date_out_of_range"
    assert future["error"]["code"] == "date_out_of_range"


async def test_unknown_service_and_provider_mismatch(client: httpx.AsyncClient) -> None:
    unknown = await availability(client, expect=404, service_id="braces", date=TUESDAY)
    mismatch = await availability(
        client, expect=422, service_id="checkup", date=TUESDAY, provider_id="lee"
    )
    missing = await availability(
        client, expect=404, service_id="cleaning", date=TUESDAY, provider_id="nobody"
    )

    assert unknown["error"]["code"] == "service_not_found"
    assert mismatch["error"]["code"] == "provider_service_mismatch"
    assert missing["error"]["code"] == "provider_not_found"


async def test_malformed_date_is_a_validation_error(client: httpx.AsyncClient) -> None:
    body = await availability(client, expect=422, service_id="cleaning", date="next tuesday")

    assert body["error"]["code"] == "validation_error"
    assert body["error"]["details"][0]["loc"] == ["query", "date"]
