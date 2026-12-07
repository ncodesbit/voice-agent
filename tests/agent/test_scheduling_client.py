from __future__ import annotations

import asyncio
import datetime as dt
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from receptionist.scheduling import (
    ConflictError,
    InvalidRequestError,
    NewBooking,
    NotFoundError,
    RetryPolicy,
    SchedulingClient,
    SchedulingUnavailableError,
    UnexpectedResponseError,
)
from tests.agent.fakes import TORONTO, TUESDAY

Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]

AVAILABILITY = {
    "service": {"id": "cleaning", "name": "Cleaning", "duration_minutes": 30, "description": ""},
    "date": "2026-12-08",
    "timezone": "America/Toronto",
    "is_open": True,
    "slots": [
        {
            "start": "2026-12-08T09:00:00-05:00",
            "end": "2026-12-08T09:30:00-05:00",
            "provider_ids": ["lee"],
        }
    ],
    "added_later": "unknown fields are ignored",
}
BOOKING = {
    "id": "K7Q4MP",
    "status": "confirmed",
    "service": AVAILABILITY["service"],
    "provider": {"id": "lee", "name": "Jordan Lee", "title": "Hygienist"},
    "patient_name": "Alex Rivera",
    "patient_phone": "+14165550142",
    "start": "2026-12-08T09:00:00-05:00",
    "end": "2026-12-08T09:30:00-05:00",
    "notes": None,
}


def error(status: int, code: str, message: str = "nope", **headers: str) -> httpx.Response:
    return httpx.Response(
        status,
        json={"error": {"code": code, "message": message, "request_id": "srv-1"}},
        headers=headers,
    )


class Harness:
    """A client wired to a scripted transport; backoff sleeps are recorded, not slept."""

    def __init__(self, handler: Handler, **options: Any) -> None:
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

        async def transport_handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            result = handler(request)
            return await result if asyncio.iscoroutine(result) else result  # type: ignore[return-value]

        async def record_sleep(delay: float) -> None:
            self.sleeps.append(delay)

        options.setdefault("retry", RetryPolicy(max_retries=2, backoff_base=0.2))
        self.client = SchedulingClient(
            "http://scheduling.test",
            transport=httpx.MockTransport(transport_handler),
            sleep=record_sleep,
            rand=lambda: 1.0,  # take the full backoff so delays are predictable
            **options,
        )


def scripted(*responses: httpx.Response | Exception) -> Handler:
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return handler


async def test_parses_typed_availability_and_sends_tracing_headers() -> None:
    harness = Harness(scripted(httpx.Response(200, json=AVAILABILITY)))

    result = await harness.client.get_availability("cleaning", TUESDAY, provider_id="lee")

    assert result.slots[0].start == dt.datetime(2026, 12, 8, 9, 0, tzinfo=TORONTO)
    request = harness.requests[0]
    assert request.url.params == httpx.QueryParams(
        {"service_id": "cleaning", "date": "2026-12-08", "provider_id": "lee"}
    )
    assert len(request.headers["X-Request-ID"]) == 32
    assert request.headers["User-Agent"].startswith("receptionist-agent/")


async def test_retries_5xx_with_exponential_backoff_and_one_request_id() -> None:
    harness = Harness(
        scripted(
            httpx.Response(503),
            httpx.Response(502),
            httpx.Response(200, json=AVAILABILITY),
        )
    )

    await harness.client.get_availability("cleaning", TUESDAY)

    assert len(harness.requests) == 3
    assert harness.sleeps == [0.2, 0.4]
    assert len({r.headers["X-Request-ID"] for r in harness.requests}) == 1


async def test_gives_up_after_bounded_retries() -> None:
    harness = Harness(scripted(*(httpx.Response(503) for _ in range(3))))

    with pytest.raises(SchedulingUnavailableError, match="HTTP 503"):
        await harness.client.list_services()

    assert len(harness.requests) == 3  # one attempt plus two retries


async def test_honours_retry_after_up_to_the_backoff_cap() -> None:
    harness = Harness(
        scripted(
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.Response(429, headers={"Retry-After": "120"}),
            httpx.Response(200, json=[]),
        )
    )

    await harness.client.list_services()

    assert harness.sleeps == [1.0, 2.0]


async def test_connection_errors_are_retried() -> None:
    request = httpx.Request("GET", "http://scheduling.test/v1/services")
    harness = Harness(
        scripted(httpx.ConnectError("refused", request=request), httpx.Response(200, json=[]))
    )

    assert await harness.client.list_services() == []
    assert len(harness.requests) == 2


async def test_booking_retries_reuse_the_idempotency_key() -> None:
    request = httpx.Request("POST", "http://scheduling.test/v1/bookings")
    harness = Harness(
        scripted(
            httpx.ReadTimeout("slow", request=request),  # may or may not have been applied
            httpx.Response(201, json=BOOKING),
        )
    )
    new = NewBooking(
        service_id="cleaning",
        start=dt.datetime(2026, 12, 8, 9, 0, tzinfo=TORONTO),
        patient_name="Alex Rivera",
        patient_phone="416-555-0142",
    )

    booked = await harness.client.create_booking(new, idempotency_key="key-1")

    assert booked.id == "K7Q4MP"
    assert [r.headers["Idempotency-Key"] for r in harness.requests] == ["key-1", "key-1"]
    assert json.loads(harness.requests[0].content) == {
        "service_id": "cleaning",
        "start": "2026-12-08T09:00:00-05:00",
        "patient_name": "Alex Rivera",
        "patient_phone": "416-555-0142",
    }


async def test_ambiguous_failures_are_not_retried_for_unsafe_requests() -> None:
    request = httpx.Request("POST", "http://scheduling.test/v1/anything")
    harness = Harness(scripted(httpx.ReadTimeout("slow", request=request)))

    with pytest.raises(SchedulingUnavailableError, match="ReadTimeout"):
        await harness.client._request("POST", "/v1/anything", retry_safe=False)

    assert len(harness.requests) == 1


async def test_overall_deadline_bounds_slow_responses() -> None:
    async def slow(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json=[])

    harness = Harness(slow, deadline=0.05)

    with pytest.raises(SchedulingUnavailableError, match=r"did not answer within 0\.05s"):
        await harness.client.list_services()


@pytest.mark.parametrize(
    ("response", "expected", "code"),
    [
        (error(404, "booking_not_found"), NotFoundError, "booking_not_found"),
        (error(409, "slot_unavailable"), ConflictError, "slot_unavailable"),
        (error(422, "invalid_slot"), InvalidRequestError, "invalid_slot"),
        (error(400, "bad_request"), InvalidRequestError, "bad_request"),
        (error(401, "unauthorized"), UnexpectedResponseError, "unauthorized"),
        (httpx.Response(404, text="<html>not json</html>"), NotFoundError, None),
    ],
)
async def test_maps_http_errors_to_domain_exceptions_without_retrying(
    response: httpx.Response, expected: type[Exception], code: str | None
) -> None:
    harness = Harness(scripted(response))

    with pytest.raises(expected) as caught:
        await harness.client.get_booking("K7Q4MP")

    assert getattr(caught.value, "code", None) == code
    assert len(harness.requests) == 1


async def test_error_carries_server_message_and_request_id() -> None:
    harness = Harness(
        scripted(error(409, "slot_unavailable", "That time is taken.", **{"X-Request-ID": "r-9"}))
    )

    with pytest.raises(ConflictError) as caught:
        await harness.client.cancel_booking("K7Q4MP")

    assert caught.value.message == "That time is taken."
    assert caught.value.status_code == 409
    assert caught.value.request_id == "r-9"


async def test_unexpected_success_body_is_reported_not_trusted() -> None:
    harness = Harness(scripted(httpx.Response(200, json={"id": "only an id"})))

    with pytest.raises(UnexpectedResponseError):
        await harness.client.get_booking("K7Q4MP")


async def test_caller_supplied_ids_cannot_escape_the_path() -> None:
    harness = Harness(scripted(httpx.Response(200, json=BOOKING)))

    await harness.client.get_booking("../admin?x=1")

    assert harness.requests[0].url.raw_path == b"/v1/bookings/..%2Fadmin%3Fx%3D1"


async def test_reschedule_sends_offset_aware_start() -> None:
    harness = Harness(scripted(httpx.Response(200, json=BOOKING)))

    await harness.client.reschedule_booking(
        "K7Q4MP", dt.datetime(2026, 12, 9, 13, 0, tzinfo=TORONTO)
    )

    assert json.loads(harness.requests[0].content) == {"start": "2026-12-09T13:00:00-05:00"}
