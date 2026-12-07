"""Failures callers can act on, independent of HTTP details."""

from __future__ import annotations


class SchedulingError(Exception):
    """Base class. `code` is the API's machine-readable error code when there is one."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.request_id = request_id


class SchedulingUnavailableError(SchedulingError):
    """The API could not be reached or kept failing after retries."""


class NotFoundError(SchedulingError):
    """404: unknown booking, service or provider."""


class ConflictError(SchedulingError):
    """409: the slot was taken, or the booking can no longer be changed."""


class InvalidRequestError(SchedulingError):
    """400/422: the API rejected the request as invalid."""


class UnexpectedResponseError(SchedulingError):
    """The API answered with something this client does not understand."""
