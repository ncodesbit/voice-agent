"""HTTP client for the scheduling API with timeouts, bounded retries and error mapping.

Retry rules:
* Connection failures (the request never reached the server) are retried for every
  operation.
* Timeouts mid-request, dropped connections and 429/5xx responses are retried only for
  operations that are safe to repeat: reads, cancel and reschedule (idempotent by the
  API's contract) and booking creation, which always carries an Idempotency-Key so the
  server replays the first result instead of booking twice.
* Every operation has an overall deadline covering all attempts, so a slow API costs
  the caller a bounded pause rather than an open-ended silence.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import random
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self
from urllib.parse import quote

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from receptionist import __version__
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
    Provider,
    Service,
)

logger = logging.getLogger(__name__)

_SERVICES = TypeAdapter(list[Service])
_PROVIDERS = TypeAdapter(list[Provider])
_BOOKINGS = TypeAdapter(list[Booking])


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_retries: int = 2
    backoff_base: float = 0.2
    backoff_max: float = 2.0
    retry_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})

    def backoff(self, attempt: int, rand: Callable[[], float]) -> float:
        """Exponential backoff with full jitter, for the retry following `attempt`."""
        ceiling = min(self.backoff_max, self.backoff_base * 2.0 ** (attempt - 1))
        return ceiling * rand()


class SchedulingClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 2.5,
        deadline: float = 6.0,
        retry: RetryPolicy | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 1.0)),
            transport=transport,
            headers={
                "Accept": "application/json",
                "User-Agent": f"receptionist-agent/{__version__}",
            },
        )
        self._deadline = deadline
        self._retry = retry or RetryPolicy()
        self._sleep = sleep
        self._rand = rand

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    # ------------------------------------------------------------------- operations

    async def get_clinic(self) -> Clinic:
        response = await self._request("GET", "/v1/clinic", retry_safe=True)
        return _parse(response, Clinic)

    async def list_services(self) -> list[Service]:
        response = await self._request("GET", "/v1/services", retry_safe=True)
        return _parse_list(response, _SERVICES)

    async def list_providers(self) -> list[Provider]:
        response = await self._request("GET", "/v1/providers", retry_safe=True)
        return _parse_list(response, _PROVIDERS)

    async def get_availability(
        self, service_id: str, day: dt.date, provider_id: str | None = None
    ) -> Availability:
        params = {"service_id": service_id, "date": day.isoformat()}
        if provider_id is not None:
            params["provider_id"] = provider_id
        response = await self._request("GET", "/v1/availability", params=params, retry_safe=True)
        return _parse(response, Availability)

    async def create_booking(self, booking: NewBooking, *, idempotency_key: str) -> Booking:
        response = await self._request(
            "POST",
            "/v1/bookings",
            json=booking.model_dump(mode="json", exclude_none=True),
            headers={"Idempotency-Key": idempotency_key},
            retry_safe=True,  # the server deduplicates on the key
        )
        return _parse(response, Booking)

    async def get_booking(self, booking_id: str) -> Booking:
        response = await self._request(
            "GET", f"/v1/bookings/{_segment(booking_id)}", retry_safe=True
        )
        return _parse(response, Booking)

    async def find_bookings(self, phone: str) -> list[Booking]:
        response = await self._request(
            "GET", "/v1/bookings", params={"phone": phone}, retry_safe=True
        )
        return _parse(response, _BookingList).bookings

    async def cancel_booking(self, booking_id: str) -> Booking:
        response = await self._request(
            "POST", f"/v1/bookings/{_segment(booking_id)}/cancel", retry_safe=True
        )
        return _parse(response, Booking)

    async def reschedule_booking(
        self, booking_id: str, start: dt.datetime, provider_id: str | None = None
    ) -> Booking:
        body: dict[str, Any] = {"start": start.isoformat()}
        if provider_id is not None:
            body["provider_id"] = provider_id
        response = await self._request(
            "POST",
            f"/v1/bookings/{_segment(booking_id)}/reschedule",
            json=body,
            retry_safe=True,  # moving to the same target twice leaves the same state
        )
        return _parse(response, Booking)

    # ----------------------------------------------------------------- transport

    async def _request(
        self,
        method: str,
        path: str,
        *,
        retry_safe: bool,
        params: Mapping[str, str] | None = None,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        request_id = uuid.uuid4().hex
        try:
            async with asyncio.timeout(self._deadline):
                return await self._send_with_retries(
                    method,
                    path,
                    retry_safe=retry_safe,
                    request_id=request_id,
                    params=params,
                    json=json,
                    headers={"X-Request-ID": request_id, **(headers or {})},
                )
        except TimeoutError as exc:
            raise SchedulingUnavailableError(
                f"scheduling API did not answer within {self._deadline:g}s",
                request_id=request_id,
            ) from exc

    async def _send_with_retries(
        self,
        method: str,
        path: str,
        *,
        retry_safe: bool,
        request_id: str,
        params: Mapping[str, str] | None,
        json: Any,
        headers: Mapping[str, str],
    ) -> httpx.Response:
        attempt = 0
        while True:
            attempt += 1
            started = time.perf_counter()
            failure: str
            retryable: bool
            cause: Exception | None
            retry_after: float | None = None
            try:
                response = await self._http.request(
                    method, path, params=params, json=json, headers=headers
                )
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                # Never reached the server: always safe to try again.
                failure, retryable, cause = type(exc).__name__, True, exc
            except httpx.TransportError as exc:  # read/write timeouts, dropped connections
                failure, retryable, cause = type(exc).__name__, retry_safe, exc
            else:
                logger.debug(
                    "scheduling api response",
                    extra={
                        "method": method,
                        "path": path,
                        "status": response.status_code,
                        "attempt": attempt,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                        "request_id": request_id,
                    },
                )
                if response.is_success:
                    return response
                if response.status_code not in self._retry.retry_statuses:
                    raise _map_error(response, request_id)
                failure, retryable, cause = f"HTTP {response.status_code}", retry_safe, None
                retry_after = _retry_after_seconds(response)

            if not retryable or attempt > self._retry.max_retries:
                raise SchedulingUnavailableError(
                    f"scheduling API unavailable ({failure})", request_id=request_id
                ) from cause

            delay = self._retry.backoff(attempt, self._rand)
            if retry_after is not None:
                delay = min(max(delay, retry_after), self._retry.backoff_max)
            logger.warning(
                "retrying scheduling api request",
                extra={
                    "method": method,
                    "path": path,
                    "failure": failure,
                    "attempt": attempt,
                    "delay_s": round(delay, 3),
                    "request_id": request_id,
                },
            )
            await self._sleep(delay)


class _BookingList(BaseModel):
    bookings: list[Booking]


def _segment(value: str) -> str:
    """Encode a caller-supplied ID as a single path segment."""
    return quote(value.strip(), safe="")


def _parse[M: BaseModel](response: httpx.Response, model: type[M]) -> M:
    try:
        return model.model_validate_json(response.content)
    except ValidationError as exc:
        raise UnexpectedResponseError(
            f"unexpected response shape from {response.request.url.path}",
            status_code=response.status_code,
        ) from exc


def _parse_list[T](response: httpx.Response, adapter: TypeAdapter[list[T]]) -> list[T]:
    try:
        return adapter.validate_json(response.content)
    except ValidationError as exc:
        raise UnexpectedResponseError(
            f"unexpected response shape from {response.request.url.path}",
            status_code=response.status_code,
        ) from exc


def _map_error(response: httpx.Response, request_id: str) -> SchedulingError:
    code: str | None = None
    message = f"HTTP {response.status_code}"
    try:
        error = response.json()["error"]
        code, message = str(error["code"]), str(error["message"])
    except (ValueError, KeyError, TypeError):
        pass
    kwargs: dict[str, Any] = {
        "code": code,
        "status_code": response.status_code,
        "request_id": response.headers.get("X-Request-ID", request_id),
    }
    status = response.status_code
    if status == 404:
        return NotFoundError(message, **kwargs)
    if status == 409:
        return ConflictError(message, **kwargs)
    if status in (400, 422):
        return InvalidRequestError(message, **kwargs)
    if status >= 500:
        return SchedulingUnavailableError(message, **kwargs)
    return UnexpectedResponseError(message, **kwargs)


def _retry_after_seconds(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None
