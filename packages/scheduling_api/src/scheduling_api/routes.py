from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, cast
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from scheduling_api.errors import InvalidRequestError
from scheduling_api.models import Booking
from scheduling_api.phone import normalize_phone
from scheduling_api.schemas import (
    AvailabilityOut,
    BookingCreate,
    BookingList,
    BookingOut,
    BookingReschedule,
    ClinicOut,
    ErrorResponse,
    OpeningHoursOut,
    ProviderOut,
    ProviderSummary,
    ServiceOut,
    SlotOut,
)
from scheduling_api.service import BookingService

router = APIRouter(prefix="/v1")

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_ERRORS: dict[int | str, dict[str, Any]] = {
    status: {"model": ErrorResponse} for status in (404, 409, 422)
}


def get_booking_service(request: Request) -> BookingService:
    return cast(BookingService, request.app.state.booking_service)


Bookings = Annotated[BookingService, Depends(get_booking_service)]


@router.get("/clinic", response_model=ClinicOut, summary="Clinic profile and opening hours")
async def get_clinic(bookings: Bookings) -> ClinicOut:
    policy = bookings.policy
    hours = await bookings.opening_hours()
    return ClinicOut(
        name=policy.name,
        timezone=policy.tz.key,
        slot_minutes=int(policy.step.total_seconds() // 60),
        buffer_minutes=int(policy.buffer.total_seconds() // 60),
        min_notice_minutes=int(policy.min_notice.total_seconds() // 60),
        booking_horizon_days=policy.horizon_days,
        opening_hours=[
            OpeningHoursOut(
                weekday=row.weekday,
                weekday_name=_WEEKDAYS[row.weekday],
                opens=row.opens_at,
                closes=row.closes_at,
            )
            for row in hours
        ],
    )


@router.get("/services", response_model=list[ServiceOut], summary="Bookable services")
async def list_services(bookings: Bookings) -> list[ServiceOut]:
    return [ServiceOut.model_validate(service) for service in await bookings.list_services()]


@router.get("/providers", response_model=list[ProviderOut], summary="Clinicians")
async def list_providers(bookings: Bookings) -> list[ProviderOut]:
    return [
        ProviderOut(
            id=provider.id,
            name=provider.name,
            title=provider.title,
            service_ids=[service.id for service in provider.services],
        )
        for provider in await bookings.list_providers()
    ]


@router.get(
    "/availability",
    response_model=AvailabilityOut,
    responses=_ERRORS,
    summary="Free start times for a service on a date",
)
async def get_availability(
    bookings: Bookings,
    service_id: Annotated[str, Query(min_length=1, max_length=32)],
    date: Annotated[dt.date, Query(description="Clinic-local date, YYYY-MM-DD")],
    provider_id: Annotated[str | None, Query(max_length=32)] = None,
) -> AvailabilityOut:
    result = await bookings.availability(service_id, date, provider_id)
    tz = bookings.policy.tz
    return AvailabilityOut(
        service=ServiceOut.model_validate(result.service),
        date=result.day,
        timezone=tz.key,
        is_open=result.is_open,
        slots=[
            SlotOut(
                start=slot.start.astimezone(tz),
                end=slot.end.astimezone(tz),
                provider_ids=slot.provider_ids,
            )
            for slot in result.slots
        ],
    )


@router.post(
    "/bookings",
    response_model=BookingOut,
    status_code=201,
    responses=_ERRORS,
    summary="Book an appointment",
    description=(
        "Send an `Idempotency-Key` header to make retries safe: a repeated request with "
        "the same key and body returns the original booking (with `Idempotent-Replayed: "
        "true`) instead of creating a second one."
    ),
)
async def create_booking(
    body: BookingCreate,
    bookings: Bookings,
    response: Response,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=255)
    ] = None,
) -> BookingOut:
    booking, replayed = await bookings.create_booking(
        service_id=body.service_id,
        start=body.start,
        patient_name=body.patient_name,
        patient_phone=body.patient_phone,
        provider_id=body.provider_id,
        notes=body.notes,
        idempotency_key=idempotency_key,
    )
    if replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return _booking_out(booking, bookings.policy.tz)


@router.get(
    "/bookings",
    response_model=BookingList,
    responses=_ERRORS,
    summary="Find bookings by phone number",
)
async def find_bookings(
    bookings: Bookings,
    phone: Annotated[str, Query(min_length=7, max_length=32)],
    include_past: bool = False,
    include_cancelled: bool = False,
) -> BookingList:
    try:
        normalized = normalize_phone(phone)
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc
    found = await bookings.find_bookings(
        normalized, include_past=include_past, include_cancelled=include_cancelled
    )
    return BookingList(bookings=[_booking_out(b, bookings.policy.tz) for b in found])


@router.get(
    "/bookings/{booking_id}",
    response_model=BookingOut,
    responses=_ERRORS,
    summary="Get a booking",
)
async def get_booking(booking_id: str, bookings: Bookings) -> BookingOut:
    return _booking_out(await bookings.get_booking(booking_id), bookings.policy.tz)


@router.post(
    "/bookings/{booking_id}/cancel",
    response_model=BookingOut,
    responses=_ERRORS,
    summary="Cancel a booking (idempotent)",
)
async def cancel_booking(booking_id: str, bookings: Bookings) -> BookingOut:
    return _booking_out(await bookings.cancel_booking(booking_id), bookings.policy.tz)


@router.post(
    "/bookings/{booking_id}/reschedule",
    response_model=BookingOut,
    responses=_ERRORS,
    summary="Move a booking to a new time (atomic)",
)
async def reschedule_booking(
    booking_id: str, body: BookingReschedule, bookings: Bookings
) -> BookingOut:
    booking = await bookings.reschedule_booking(
        booking_id, start=body.start, provider_id=body.provider_id
    )
    return _booking_out(booking, bookings.policy.tz)


def _booking_out(booking: Booking, tz: ZoneInfo) -> BookingOut:
    return BookingOut(
        id=booking.id,
        status=booking.status,
        service=ServiceOut.model_validate(booking.service),
        provider=ProviderSummary.model_validate(booking.provider),
        patient_name=booking.patient_name,
        patient_phone=booking.patient_phone,
        start=booking.start_at.astimezone(tz),
        end=booking.end_at.astimezone(tz),
        notes=booking.notes,
        created_at=booking.created_at,
        updated_at=booking.updated_at,
        cancelled_at=booking.cancelled_at,
    )
