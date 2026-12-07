"""Typed HTTP client for the scheduling API."""

from receptionist.scheduling.client import RetryPolicy, SchedulingClient
from receptionist.scheduling.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    SchedulingError,
    SchedulingUnavailableError,
    UnexpectedResponseError,
)
from receptionist.scheduling.models import (
    Availability,
    Booking,
    Clinic,
    NewBooking,
    OpeningHours,
    Provider,
    Service,
    Slot,
)

__all__ = [
    "Availability",
    "Booking",
    "Clinic",
    "ConflictError",
    "InvalidRequestError",
    "NewBooking",
    "NotFoundError",
    "OpeningHours",
    "Provider",
    "RetryPolicy",
    "SchedulingClient",
    "SchedulingError",
    "SchedulingUnavailableError",
    "Service",
    "Slot",
    "UnexpectedResponseError",
]
