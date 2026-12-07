"""In-memory stand-ins for the scheduling API, shaped like `SchedulingClient`."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from receptionist.messages import CallerMessage
from receptionist.scheduling.errors import NotFoundError, SchedulingError
from receptionist.scheduling.models import (
    Availability,
    Booking,
    NewBooking,
    Provider,
    ProviderSummary,
    Service,
    Slot,
)

TORONTO = ZoneInfo("America/Toronto")
NOW = dt.datetime(2026, 12, 7, 15, 0, tzinfo=dt.UTC)  # Monday 10:00 in Toronto
TUESDAY = dt.date(2026, 12, 8)

CLEANING = Service(id="cleaning", name="Cleaning", duration_minutes=30, description="Scale")
CHECKUP = Service(id="checkup", name="Check-up", duration_minutes=45, description="Exam")
WHITENING = Service(id="whitening", name="Whitening", duration_minutes=60, description="")
HALE = Provider(id="hale", name="Dr. Robin Hale", title="Dentist", service_ids=["checkup"])
LEE = Provider(id="lee", name="Jordan Lee", title="Hygienist", service_ids=["cleaning"])
ORTIZ = Provider(id="ortiz", name="Sam Ortiz", title="Hygienist", service_ids=["cleaning"])


def local(day: dt.date, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=TORONTO)


def slots(day: dt.date, *times: tuple[int, int], minutes: int = 30) -> list[Slot]:
    return [
        Slot(
            start=local(day, h, m),
            end=local(day, h, m) + dt.timedelta(minutes=minutes),
            provider_ids=["lee"],
        )
        for h, m in times
    ]


def open_day(*times: tuple[int, int], day: dt.date = TUESDAY) -> Availability:
    return Availability(
        service=CLEANING,
        date=day,
        timezone="America/Toronto",
        is_open=True,
        slots=slots(day, *times),
    )


def booking(
    booking_id: str = "K7Q4MP",
    *,
    start: dt.datetime | None = None,
    status: str = "confirmed",
    service: Service = CLEANING,
) -> Booking:
    begins = start or local(TUESDAY, 9)
    return Booking.model_validate(
        {
            "id": booking_id,
            "status": status,
            "service": service.model_dump(),
            "provider": ProviderSummary(id="lee", name="Jordan Lee", title="Hygienist"),
            "patient_name": "Alex Rivera",
            "patient_phone": "+14165550142",
            "start": begins,
            "end": begins + dt.timedelta(minutes=service.duration_minutes),
        }
    )


class FakeBackend:
    def __init__(self) -> None:
        self.services = [CLEANING, CHECKUP, WHITENING]
        self.providers = [HALE, LEE, ORTIZ]
        self.availability: Availability | None = None
        self.bookings: dict[str, Booking] = {"K7Q4MP": booking()}
        self.by_phone: list[Booking] = [booking()]
        self.error: SchedulingError | None = None
        self.calls: list[str] = []
        self.created: list[tuple[NewBooking, str]] = []
        self.rescheduled: list[tuple[str, dt.datetime]] = []
        self._replays: dict[str, Booking] = {}

    def _enter(self, name: str) -> None:
        self.calls.append(name)
        if self.error is not None:
            raise self.error

    async def list_services(self) -> list[Service]:
        self._enter("list_services")
        return self.services

    async def list_providers(self) -> list[Provider]:
        self._enter("list_providers")
        return self.providers

    async def get_availability(
        self, service_id: str, day: dt.date, provider_id: str | None = None
    ) -> Availability:
        self._enter(f"get_availability:{service_id}:{day}:{provider_id}")
        assert self.availability is not None, "test forgot to set availability"
        return self.availability

    async def create_booking(self, booking: NewBooking, *, idempotency_key: str) -> Booking:
        self._enter("create_booking")
        self.created.append((booking, idempotency_key))
        if idempotency_key in self._replays:
            return self._replays[idempotency_key]
        created = booking_for(booking, f"B{len(self._replays) + 1:05d}")
        self._replays[idempotency_key] = created
        return created

    async def get_booking(self, booking_id: str) -> Booking:
        self._enter("get_booking")
        if booking_id.upper() not in self.bookings:
            raise NotFoundError("No booking", code="booking_not_found", status_code=404)
        return self.bookings[booking_id.upper()]

    async def find_bookings(self, phone: str) -> list[Booking]:
        self._enter("find_bookings")
        return self.by_phone

    async def cancel_booking(self, booking_id: str) -> Booking:
        self._enter("cancel_booking")
        found = await self.get_booking(booking_id)
        return found.model_copy(update={"status": "cancelled"})

    async def reschedule_booking(
        self, booking_id: str, start: dt.datetime, provider_id: str | None = None
    ) -> Booking:
        self._enter("reschedule_booking")
        self.rescheduled.append((booking_id, start))
        found = await self.get_booking(booking_id)
        return found.model_copy(update={"start": start, "end": start + dt.timedelta(minutes=30)})


def booking_for(request: NewBooking, booking_id: str) -> Booking:
    service = next(s for s in (CLEANING, CHECKUP, WHITENING) if s.id == request.service_id)
    created = booking(booking_id, start=request.start, service=service)
    return created.model_copy(
        update={"patient_name": request.patient_name, "patient_phone": request.patient_phone}
    )


class RecordingSink:
    def __init__(self) -> None:
        self.messages: list[CallerMessage] = []

    async def record(self, message: CallerMessage) -> None:
        self.messages.append(message)
