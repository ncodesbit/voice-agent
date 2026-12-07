from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest

from tests.scheduling_api.conftest import (
    PHONE,
    PHONE_E164,
    TUESDAY,
    FrozenClock,
    booking_body,
)


async def book(client: httpx.AsyncClient, *, expect: int = 201, **overrides: Any) -> Any:
    response = await client.post("/v1/bookings", json=booking_body(**overrides))
    assert response.status_code == expect, response.text
    return response.json()


async def free_times(client: httpx.AsyncClient, **params: str) -> list[str]:
    response = await client.get("/v1/availability", params={"date": TUESDAY, **params})
    assert response.status_code == 200, response.text
    return [slot["start"][11:16] for slot in response.json()["slots"]]


class TestCreate:
    async def test_creates_confirmed_booking_in_clinic_time(
        self, client: httpx.AsyncClient
    ) -> None:
        booking = await book(client, notes="Prefers mornings")

        assert len(booking["id"]) == 6
        assert booking["status"] == "confirmed"
        assert booking["start"] == "2026-12-08T09:00:00-05:00"
        assert booking["end"] == "2026-12-08T09:30:00-05:00"
        assert booking["patient_phone"] == PHONE_E164
        assert booking["service"]["id"] == "cleaning"
        assert booking["provider"]["id"] == "lee"  # first free eligible provider
        assert booking["notes"] == "Prefers mornings"
        assert booking["created_at"].endswith("Z")

    async def test_accepts_any_utc_offset(self, client: httpx.AsyncClient) -> None:
        booking = await book(client, start=f"{TUESDAY}T14:00:00Z")

        assert booking["start"] == "2026-12-08T09:00:00-05:00"

    async def test_same_slot_goes_to_next_free_provider_then_conflicts(
        self, client: httpx.AsyncClient
    ) -> None:
        first = await book(client)
        second = await book(client)
        third = await book(client, expect=409)

        assert {first["provider"]["id"], second["provider"]["id"]} == {"lee", "ortiz"}
        assert third["error"]["code"] == "slot_unavailable"

    async def test_double_booking_a_named_provider_is_rejected(
        self, client: httpx.AsyncClient
    ) -> None:
        await book(client, provider_id="ortiz")
        overlapping = await book(
            client, expect=409, provider_id="ortiz", start=f"{TUESDAY}T09:15:00-05:00"
        )

        assert overlapping["error"]["code"] == "slot_unavailable"

    @pytest.mark.parametrize(
        ("start", "reason"),
        [
            (f"{TUESDAY}T09:05:00-05:00", "off the 15-minute grid"),
            (f"{TUESDAY}T11:45:00-05:00", "runs into lunch"),
            (f"{TUESDAY}T16:45:00-05:00", "runs past closing"),
            (f"{TUESDAY}T07:00:00-05:00", "before opening"),
            ("2026-12-13T10:00:00-05:00", "clinic closed on Sunday"),
            ("2026-12-07T10:30:00-05:00", "less than 60 minutes' notice"),
        ],
    )
    async def test_rejects_unbookable_start(
        self, client: httpx.AsyncClient, start: str, reason: str
    ) -> None:
        error = await book(client, expect=422, start=start)

        assert error["error"]["code"] == "invalid_slot", reason

    @pytest.mark.parametrize(
        "overrides",
        [
            {"start": f"{TUESDAY}T09:00:00"},  # naive datetime
            {"patient_phone": "12345"},
            {"patient_phone": "416-555-01"},
            {"patient_name": "   "},
            {"service_id": None},
            {"unexpected": "field"},
        ],
    )
    async def test_validation_errors_use_the_envelope(
        self, client: httpx.AsyncClient, overrides: dict[str, Any]
    ) -> None:
        error = await book(client, expect=422, **overrides)

        assert error["error"]["code"] == "validation_error"
        assert error["error"]["details"]
        assert "12345" not in str(error)  # the rejected input is not echoed back


class TestIdempotency:
    async def test_retry_with_same_key_returns_original_booking(
        self, client: httpx.AsyncClient
    ) -> None:
        headers = {"Idempotency-Key": "call-123-booking-1"}
        first = await client.post("/v1/bookings", json=booking_body(), headers=headers)
        retry = await client.post("/v1/bookings", json=booking_body(), headers=headers)

        assert first.status_code == retry.status_code == 201
        assert retry.json()["id"] == first.json()["id"]
        assert retry.headers["Idempotent-Replayed"] == "true"
        assert "Idempotent-Replayed" not in first.headers
        listed = await client.get("/v1/bookings", params={"phone": PHONE})
        assert len(listed.json()["bookings"]) == 1

    async def test_reusing_a_key_for_a_different_request_is_rejected(
        self, client: httpx.AsyncClient
    ) -> None:
        headers = {"Idempotency-Key": "call-123-booking-1"}
        await client.post("/v1/bookings", json=booking_body(), headers=headers)
        other = await client.post(
            "/v1/bookings",
            json=booking_body(start=f"{TUESDAY}T10:00:00-05:00"),
            headers=headers,
        )

        assert other.status_code == 422
        assert other.json()["error"]["code"] == "idempotency_key_reused"

    async def test_failed_attempt_does_not_burn_the_key(self, client: httpx.AsyncClient) -> None:
        headers = {"Idempotency-Key": "k-1"}
        await book(client, provider_id="lee")
        refused = await client.post(
            "/v1/bookings", json=booking_body(provider_id="lee"), headers=headers
        )
        await client.post(f"/v1/bookings/{(await book(client, provider_id='ortiz'))['id']}/cancel")
        assert refused.status_code == 409

        # Nothing was recorded for the refused attempt, so the key is still usable.
        later = await client.post(
            "/v1/bookings",
            json=booking_body(provider_id="lee", start=f"{TUESDAY}T10:00:00-05:00"),
            headers=headers,
        )
        assert later.status_code == 201


class TestLookup:
    async def test_get_booking_is_case_and_separator_insensitive(
        self, client: httpx.AsyncClient
    ) -> None:
        booking = await book(client)
        spoken = f"{booking['id'][:3].lower()}-{booking['id'][3:].lower()}"

        found = await client.get(f"/v1/bookings/{spoken}")

        assert found.status_code == 200
        assert found.json()["id"] == booking["id"]

    async def test_unknown_booking_is_404(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/v1/bookings/ZZZZZZ")

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "booking_not_found"

    async def test_find_by_phone_normalises_formats_and_hides_past(
        self, client: httpx.AsyncClient, clock: FrozenClock
    ) -> None:
        await book(client)
        await book(client, service_id="checkup", start="2026-12-09T13:00:00-05:00")

        by_e164 = await client.get("/v1/bookings", params={"phone": "+1 416 555 0142"})
        assert [b["service"]["id"] for b in by_e164.json()["bookings"]] == [
            "cleaning",
            "checkup",
        ]

        clock.advance(timedelta(days=1, hours=1))  # Tuesday 11:00: the cleaning is over
        upcoming = await client.get("/v1/bookings", params={"phone": PHONE})
        everything = await client.get(
            "/v1/bookings", params={"phone": PHONE, "include_past": "true"}
        )
        assert [b["service"]["id"] for b in upcoming.json()["bookings"]] == ["checkup"]
        assert len(everything.json()["bookings"]) == 2

    async def test_find_rejects_unusable_phone(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/v1/bookings", params={"phone": "5550142"})

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_request"


class TestCancel:
    async def test_cancel_frees_the_slot_and_is_idempotent(self, client: httpx.AsyncClient) -> None:
        booking = await book(client, provider_id="lee")
        assert "09:00" not in await free_times(client, service_id="cleaning", provider_id="lee")

        first = await client.post(f"/v1/bookings/{booking['id']}/cancel")
        again = await client.post(f"/v1/bookings/{booking['id']}/cancel")

        assert first.status_code == again.status_code == 200
        assert first.json()["status"] == "cancelled"
        assert again.json()["cancelled_at"] == first.json()["cancelled_at"]
        assert "09:00" in await free_times(client, service_id="cleaning", provider_id="lee")

    async def test_cannot_cancel_an_appointment_that_has_started(
        self, client: httpx.AsyncClient, clock: FrozenClock
    ) -> None:
        booking = await book(client)
        clock.advance(timedelta(days=1))  # Tuesday 10:00

        response = await client.post(f"/v1/bookings/{booking['id']}/cancel")

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "booking_not_active"


class TestReschedule:
    async def test_moves_booking_and_releases_old_slot(self, client: httpx.AsyncClient) -> None:
        booking = await book(client, provider_id="lee")

        moved = await client.post(
            f"/v1/bookings/{booking['id']}/reschedule",
            json={"start": f"{TUESDAY}T14:00:00-05:00"},
        )

        assert moved.status_code == 200
        assert moved.json()["start"] == "2026-12-08T14:00:00-05:00"
        assert moved.json()["provider"]["id"] == "lee"  # kept the same clinician
        lee = await free_times(client, service_id="cleaning", provider_id="lee")
        assert "09:00" in lee
        assert "14:00" not in lee

    async def test_conflict_leaves_original_booking_untouched(
        self, client: httpx.AsyncClient
    ) -> None:
        mine = await book(client, provider_id="lee")
        await book(client, provider_id="lee", start=f"{TUESDAY}T14:00:00-05:00")

        response = await client.post(
            f"/v1/bookings/{mine['id']}/reschedule",
            json={"start": f"{TUESDAY}T14:00:00-05:00", "provider_id": "lee"},
        )

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "slot_unavailable"
        unchanged = (await client.get(f"/v1/bookings/{mine['id']}")).json()
        assert unchanged["start"] == mine["start"]
        assert unchanged["updated_at"] == mine["updated_at"]
        # The original slot is still held: the rollback restored its claims.
        assert "09:00" not in await free_times(client, service_id="cleaning", provider_id="lee")

    async def test_falls_back_to_another_provider_when_current_is_busy(
        self, client: httpx.AsyncClient
    ) -> None:
        mine = await book(client, provider_id="lee")
        await book(client, provider_id="lee", start=f"{TUESDAY}T14:00:00-05:00")

        moved = await client.post(
            f"/v1/bookings/{mine['id']}/reschedule", json={"start": f"{TUESDAY}T14:00:00-05:00"}
        )

        assert moved.status_code == 200
        assert moved.json()["provider"]["id"] == "ortiz"

    async def test_rescheduling_to_the_current_time_is_a_safe_retry(
        self, client: httpx.AsyncClient
    ) -> None:
        mine = await book(client)

        again = await client.post(
            f"/v1/bookings/{mine['id']}/reschedule", json={"start": mine["start"]}
        )

        assert again.status_code == 200
        assert again.json()["start"] == mine["start"]

    async def test_cannot_reschedule_cancelled_booking(self, client: httpx.AsyncClient) -> None:
        mine = await book(client)
        await client.post(f"/v1/bookings/{mine['id']}/cancel")

        response = await client.post(
            f"/v1/bookings/{mine['id']}/reschedule", json={"start": f"{TUESDAY}T14:00:00-05:00"}
        )

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "booking_not_active"

    async def test_invalid_target_is_rejected_without_changes(
        self, client: httpx.AsyncClient
    ) -> None:
        mine = await book(client)

        response = await client.post(
            f"/v1/bookings/{mine['id']}/reschedule", json={"start": f"{TUESDAY}T12:15:00-05:00"}
        )

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_slot"
        assert (await client.get(f"/v1/bookings/{mine['id']}")).json()["start"] == mine["start"]
