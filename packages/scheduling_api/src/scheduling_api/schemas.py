"""Request and response models: the public HTTP contract."""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from scheduling_api.models import BookingStatus
from scheduling_api.phone import normalize_phone

PhoneNumber = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=7, max_length=32),
    AfterValidator(normalize_phone),
]
PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class ErrorBody(_Model):
    code: str
    message: str
    request_id: str | None = None
    details: list[dict[str, Any]] | None = None


class ErrorResponse(_Model):
    error: ErrorBody


class ServiceOut(_Model):
    id: str
    name: str
    duration_minutes: int
    description: str


class ProviderSummary(_Model):
    id: str
    name: str
    title: str


class ProviderOut(ProviderSummary):
    service_ids: list[str]


class OpeningHoursOut(_Model):
    weekday: int = Field(description="0 = Monday ... 6 = Sunday")
    weekday_name: str
    opens: dt.time
    closes: dt.time


class ClinicOut(_Model):
    name: str
    timezone: str
    slot_minutes: int
    buffer_minutes: int
    min_notice_minutes: int
    booking_horizon_days: int
    opening_hours: list[OpeningHoursOut]


class SlotOut(_Model):
    start: dt.datetime = Field(description="Start time with the clinic's UTC offset")
    end: dt.datetime
    provider_ids: list[str] = Field(description="Providers free for the whole appointment")


class AvailabilityOut(_Model):
    service: ServiceOut
    date: dt.date
    timezone: str
    is_open: bool = Field(description="False when the clinic has no opening hours that day")
    slots: list[SlotOut]


class BookingCreate(_Model):
    service_id: Identifier
    start: AwareDatetime = Field(description="Must include a UTC offset, e.g. -05:00")
    patient_name: PersonName
    patient_phone: PhoneNumber
    provider_id: Identifier | None = Field(
        default=None, description="Omit to let the clinic assign any free provider"
    )
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class BookingReschedule(_Model):
    start: AwareDatetime
    provider_id: Identifier | None = Field(
        default=None, description="Omit to keep the current provider if free, else any provider"
    )


class BookingOut(_Model):
    id: str
    status: BookingStatus
    service: ServiceOut
    provider: ProviderSummary
    patient_name: str
    patient_phone: str
    start: dt.datetime
    end: dt.datetime
    notes: str | None
    created_at: dt.datetime
    updated_at: dt.datetime
    cancelled_at: dt.datetime | None


class BookingList(_Model):
    bookings: list[BookingOut]


class Health(_Model):
    status: str
