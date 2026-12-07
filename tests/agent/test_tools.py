from __future__ import annotations

import asyncio
import datetime as dt
import itertools
import logging
import re

import pytest

from receptionist.scheduling import (
    Availability,
    ConflictError,
    InvalidRequestError,
    SchedulingUnavailableError,
    UnexpectedResponseError,
)
from receptionist.tools import UNAVAILABLE_MESSAGE, ReceptionistTools, ToolFailure
from tests.agent.fakes import (
    CLEANING,
    NOW,
    TORONTO,
    TUESDAY,
    FakeBackend,
    RecordingSink,
    booking,
    local,
    open_day,
    slots,
)


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def sink() -> RecordingSink:
    return RecordingSink()


@pytest.fixture
def tools(backend: FakeBackend, sink: RecordingSink) -> ReceptionistTools:
    keys = (f"key-{n}" for n in itertools.count(1))
    return ReceptionistTools(
        backend,
        tz=TORONTO,
        message_sink=sink,
        clock=lambda: NOW,
        new_idempotency_key=lambda: next(keys),
    )


async def book(tools: ReceptionistTools, **overrides: object) -> str:
    args: dict[str, object] = {
        "service": "cleaning",
        "start": "2026-12-08T09:00:00-05:00",
        "patient_name": "Alex Rivera",
        "phone": "(416) 555-0142",
        "confirmed": True,
    }
    args.update(overrides)
    return await tools.book_appointment(**args)  # type: ignore[arg-type]


class TestServicesAndAvailability:
    async def test_lists_services_and_caches_them_for_the_call(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        first = await tools.list_services()
        await tools.list_services()

        assert first == (
            "Services: Cleaning, 30 minutes (Scale); Check-up, 45 minutes (Exam); "
            "Whitening, 60 minutes."
        )
        assert backend.calls == ["list_services"]

    async def test_groups_openings_by_part_of_day_with_booking_hint(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        backend.availability = open_day((9, 0), (9, 15), (13, 30), (17, 45))

        text = await tools.check_availability("teeth cleaning", "2026-12-08")

        assert text.splitlines() == [
            "Cleaning (30 minutes) openings on Tuesday, December 8, in clinic time.",
            "Morning: 09:00, 09:15",
            "Afternoon: 13:30",
            "Evening: 17:45",
            "To book, pass start as 2026-12-08T<HH:MM>:00-05:00.",
            "Offer the caller two or three of these, not the whole list.",
        ]
        assert backend.calls[-1] == "get_availability:cleaning:2026-12-08:None"

    async def test_resolves_provider_by_surname_with_title(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        backend.availability = open_day((9, 0))

        text = await tools.check_availability("check-up", "2026-12-08", provider="Dr Hale")

        assert "with Dr. Robin Hale openings" in text
        assert backend.calls[-1] == "get_availability:checkup:2026-12-08:hale"

    async def test_closed_and_fully_booked_days_suggest_another_day(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        sunday = dt.date(2026, 12, 13)
        backend.availability = open_day(day=sunday).model_copy(update={"is_open": False})
        assert await tools.check_availability("cleaning", "2026-12-13") == (
            "The clinic is closed on Sunday, December 13. Suggest another day."
        )

        backend.availability = open_day()
        assert await tools.check_availability("cleaning", "2026-12-08") == (
            "No cleaning openings are left on Tuesday, December 8. Suggest another day."
        )

    async def test_lists_full_timestamps_when_offset_changes_during_the_day(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        # Not a real clinic day, but proves the agent never builds a start time with the
        # wrong UTC offset across a DST change.
        backend.availability = Availability(
            service=CLEANING,
            date=dt.date(2026, 11, 1),
            timezone="America/Toronto",
            is_open=True,
            slots=[
                *slots(dt.date(2026, 11, 1), (0, 30)),
                *slots(dt.date(2026, 11, 1), (9, 0)),
            ],
        )

        text = await tools.check_availability("cleaning", "2026-11-01")

        assert "2026-11-01T00:30:00-04:00" in text
        assert "2026-11-01T09:00:00-05:00" in text
        assert "To book" not in text

    @pytest.mark.parametrize(
        ("service", "date", "provider", "expected"),
        [
            ("braces", "2026-12-08", None, "does not offer 'braces'. Available services: Clean"),
            ("cleaning", "next tuesday", None, "Today is 2026-12-07 (Monday)"),
            ("cleaning", "2026-12-08", "Dr. Who", "Cleaning is offered by: Jordan Lee, Sam Ortiz"),
            ("cleaning", "2026-12-08", "Hale", "Dr. Robin Hale does not do cleaning"),
        ],
    )
    async def test_rejects_what_it_cannot_resolve_without_calling_the_api(
        self,
        tools: ReceptionistTools,
        backend: FakeBackend,
        service: str,
        date: str,
        provider: str | None,
        expected: str,
    ) -> None:
        with pytest.raises(ToolFailure, match=re.escape(expected)) as caught:
            await tools.check_availability(service, date, provider)

        assert caught.value.kind == "invalid"
        assert not any(call.startswith("get_availability") for call in backend.calls)


class TestBooking:
    async def test_refuses_to_book_before_the_caller_confirms(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        with pytest.raises(ToolFailure, match="get a clear yes") as caught:
            await book(tools, confirmed=False)

        assert caught.value.kind == "needs_confirmation"
        assert backend.calls == []

    async def test_books_and_reads_back_a_spoken_summary(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        text = await book(tools, notes="  first visit  ")

        assert text == (
            "Booked. Reference B00001 (read it as B, 0, 0, 0, 0, 1): Cleaning with Jordan Lee "
            "on Tuesday, December 8 at 9 AM, for Alex Rivera, phone ending 0142."
        )
        request, key = backend.created[0]
        assert request.notes == "first visit"
        assert request.start == local(TUESDAY, 9)
        assert key == "key-1"

    async def test_naive_start_is_read_as_clinic_time(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        await book(tools, start="2026-12-08T09:00")

        assert backend.created[0][0].start == local(TUESDAY, 9)

    async def test_repeated_request_reuses_its_idempotency_key(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        await book(tools)
        await book(tools, patient_name="alex rivera", phone="416.555.0142")
        await book(tools, start="2026-12-08T10:00:00-05:00")

        assert [key for _, key in backend.created] == ["key-1", "key-1", "key-2"]

    async def test_a_cancelled_booking_can_be_made_again(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        await book(tools)
        backend.bookings["B00001"] = booking("B00001")
        await tools.cancel_booking("B00001", confirmed=True)

        await book(tools)

        assert [key for _, key in backend.created] == ["key-1", "key-2"]

    async def test_taken_slot_asks_the_model_to_offer_other_times(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        await tools.list_services()  # warm the cache so only the booking call fails
        backend.error = ConflictError("Taken", code="slot_unavailable", status_code=409)

        with pytest.raises(ToolFailure, match=r"just taken\. Check availability again") as caught:
            await book(tools)

        assert caught.value.kind == "conflict"

    async def test_other_conflicts_pass_the_api_message_through(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        await tools.list_services()  # warm the cache so only the booking call fails
        backend.error = ConflictError(
            "That idempotency key was used for a different booking.",
            code="idempotency_key_reused",
            status_code=422,
        )

        with pytest.raises(ToolFailure, match="used for a different booking"):
            await book(tools)

    async def test_api_validation_errors_are_relayed(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        await tools.list_services()
        backend.error = InvalidRequestError(
            "Bookings need at least 60 minutes' notice.", code="invalid_slot", status_code=422
        )

        with pytest.raises(ToolFailure, match="rejected that: Bookings need at least 60"):
            await book(tools)

    @pytest.mark.parametrize(
        ("overrides", "expected"),
        [
            ({"phone": "555-0142"}, "phone number looks incomplete"),
            ({"patient_name": "  "}, "Ask the caller for the caller's name first"),
            ({"start": "tomorrow at 9"}, "Start times must be ISO 8601"),
        ],
    )
    async def test_validates_caller_details_before_booking(
        self,
        tools: ReceptionistTools,
        backend: FakeBackend,
        overrides: dict[str, object],
        expected: str,
    ) -> None:
        with pytest.raises(ToolFailure, match=expected):
            await book(tools, **overrides)

        assert backend.created == []


class TestExistingBookings:
    async def test_finds_upcoming_bookings_by_phone(self, tools: ReceptionistTools) -> None:
        text = await tools.find_booking(phone="416-555-0142")

        assert text.startswith("Upcoming appointments: 1. Reference K7Q4MP (read it as K, 7, Q")

    async def test_no_bookings_for_phone_suggests_next_steps(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        backend.by_phone = []

        text = await tools.find_booking(phone="416-555-0199")

        assert text.startswith("No upcoming appointments under the number ending 0199.")

    async def test_finds_by_reference_and_flags_cancelled_bookings(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        backend.bookings["K7Q4MP"] = booking(status="cancelled")

        text = await tools.find_booking(reference="k7q4mp")

        assert text.endswith("This booking is cancelled.")

    async def test_unknown_reference_suggests_phone_lookup(self, tools: ReceptionistTools) -> None:
        with pytest.raises(ToolFailure, match="look it up by phone number instead") as caught:
            await tools.find_booking(reference="ZZZZZZ")

        assert caught.value.kind == "not_found"

    async def test_needs_a_phone_or_reference(self, tools: ReceptionistTools) -> None:
        with pytest.raises(ToolFailure, match="Ask the caller for the phone number"):
            await tools.find_booking()

    async def test_cancel_requires_confirmation(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        with pytest.raises(ToolFailure) as caught:
            await tools.cancel_booking("K7Q4MP", confirmed=False)

        assert caught.value.kind == "needs_confirmation"
        assert backend.calls == []

    async def test_cancels(self, tools: ReceptionistTools) -> None:
        text = await tools.cancel_booking("K7Q4MP", confirmed=True)

        assert text.startswith("Cancelled. Reference K7Q4MP")

    async def test_reschedules_to_a_clinic_time(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        text = await tools.reschedule_booking("K7Q4MP", "2026-12-09T13:00", confirmed=True)

        assert backend.rescheduled == [("K7Q4MP", local(dt.date(2026, 12, 9), 13))]
        assert "on Wednesday, December 9 at 1 PM" in text

    async def test_reschedule_conflict_says_the_original_is_unchanged(
        self, tools: ReceptionistTools, backend: FakeBackend
    ) -> None:
        backend.error = ConflictError("Taken", code="slot_unavailable", status_code=409)

        with pytest.raises(ToolFailure, match="original appointment is unchanged"):
            await tools.reschedule_booking("K7Q4MP", "2026-12-09T13:00", confirmed=True)


class TestOutagesAndMessages:
    @pytest.mark.parametrize(
        "error",
        [
            SchedulingUnavailableError("down"),
            UnexpectedResponseError("garbled", status_code=401),
        ],
    )
    async def test_backend_failures_offer_a_message_or_ending_the_call(
        self, tools: ReceptionistTools, backend: FakeBackend, error: Exception
    ) -> None:
        backend.error = error  # type: ignore[assignment]

        with pytest.raises(ToolFailure) as caught:
            await tools.list_services()

        assert caught.value.kind == "unavailable"
        assert caught.value.message == UNAVAILABLE_MESSAGE

    async def test_takes_a_message_even_when_the_api_is_down(
        self, tools: ReceptionistTools, backend: FakeBackend, sink: RecordingSink
    ) -> None:
        backend.error = SchedulingUnavailableError("down")

        text = await tools.take_message(" Alex Rivera ", "416 555 0142", "Wants a callback")

        assert text.startswith("Message recorded for the front desk.")
        assert sink.messages[0].caller_name == "Alex Rivera"
        assert sink.messages[0].received_at == NOW
        assert backend.calls == []

    async def test_message_needs_a_reachable_number(self, tools: ReceptionistTools) -> None:
        with pytest.raises(ToolFailure, match="phone number looks incomplete"):
            await tools.take_message("Alex", "0142", "Call me")


class TestInstrumentation:
    async def test_logs_outcome_and_duration_without_arguments(
        self, tools: ReceptionistTools, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO, logger="receptionist.tools")

        await tools.find_booking(phone="416-555-0142")
        with pytest.raises(ToolFailure):
            await book(tools, confirmed=False)

        records = [r for r in caplog.records if r.getMessage() == "tool call"]
        assert [(r.tool, r.outcome) for r in records] == [  # type: ignore[attr-defined]
            ("find_booking", "ok"),
            ("book_appointment", "needs_confirmation"),
        ]
        assert all(r.duration_ms >= 0 for r in records)  # type: ignore[attr-defined]
        assert "555" not in caplog.text

    async def test_logs_cancellation_when_the_caller_interrupts(
        self, tools: ReceptionistTools, backend: FakeBackend, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO, logger="receptionist.tools")
        started = asyncio.Event()

        async def hang() -> list[object]:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        backend.list_services = hang  # type: ignore[assignment,method-assign]
        task = asyncio.create_task(tools.list_services())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert caplog.records[-1].outcome == "cancelled"  # type: ignore[attr-defined]
