"""Client-side view of the scheduling API's responses.

These are written against the HTTP contract rather than imported from the API package:
the agent and the API deploy independently, and unknown fields are ignored so the API
can add fields without breaking older agents.
"""

from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class Service(_Model):
    id: str
    name: str
    duration_minutes: int
    description: str = ""


class ProviderSummary(_Model):
    id: str
    name: str
    title: str


class Provider(ProviderSummary):
    service_ids: list[str] = []


class OpeningHours(_Model):
    weekday: int
    weekday_name: str
    opens: dt.time
    closes: dt.time


class Clinic(_Model):
    name: str
    timezone: str
    slot_minutes: int
    min_notice_minutes: int
    booking_horizon_days: int
    opening_hours: list[OpeningHours]


class Slot(_Model):
    start: AwareDatetime
    end: AwareDatetime
    provider_ids: list[str]


class Availability(_Model):
    service: Service
    date: dt.date
    timezone: str
    is_open: bool
    slots: list[Slot]


class Booking(_Model):
    id: str
    status: Literal["confirmed", "cancelled"]
    service: Service
    provider: ProviderSummary
    patient_name: str
    patient_phone: str
    start: AwareDatetime
    end: AwareDatetime
    notes: str | None = None


class NewBooking(_Model):
    service_id: str
    start: AwareDatetime
    patient_name: str
    patient_phone: str
    provider_id: str | None = None
    notes: str | None = None
