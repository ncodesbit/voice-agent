"""Domain errors. Each maps to one HTTP status and a stable, machine-readable code."""

from __future__ import annotations

from typing import ClassVar


class DomainError(Exception):
    status_code: ClassVar[int] = 400
    code: ClassVar[str] = "bad_request"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(DomainError):
    status_code = 404
    code = "not_found"


class ServiceNotFoundError(NotFoundError):
    code = "service_not_found"


class ProviderNotFoundError(NotFoundError):
    code = "provider_not_found"


class BookingNotFoundError(NotFoundError):
    code = "booking_not_found"


class InvalidRequestError(DomainError):
    status_code = 422
    code = "invalid_request"


class InvalidSlotError(InvalidRequestError):
    code = "invalid_slot"


class DateOutOfRangeError(InvalidRequestError):
    code = "date_out_of_range"


class ProviderServiceMismatchError(InvalidRequestError):
    code = "provider_service_mismatch"


class IdempotencyKeyReusedError(InvalidRequestError):
    """The key was already used with a different request body (IETF idempotency draft)."""

    code = "idempotency_key_reused"


class ConflictError(DomainError):
    status_code = 409
    code = "conflict"


class SlotUnavailableError(ConflictError):
    code = "slot_unavailable"


class BookingNotActiveError(ConflictError):
    code = "booking_not_active"
