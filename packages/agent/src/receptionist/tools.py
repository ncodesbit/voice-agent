"""What the receptionist can do, written as plain async methods with no LiveKit imports.

Each method returns short text for the language model to turn into speech, or raises
`ToolFailure` with a message telling the model what went wrong and what to offer next.
The LiveKit layer (`receptionist.agent`) only adapts these to function tools.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from receptionist.messages import CallerMessage, MessageSink
from receptionist.scheduling.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    SchedulingError,
    SchedulingUnavailableError,
)
from receptionist.scheduling.models import (
    Availability,
    Booking,
    NewBooking,
    Provider,
    Service,
)
from receptionist.speech import phone_digits, spelled, spoken_date, spoken_datetime

logger = logging.getLogger(__name__)

FailureKind = Literal["unavailable", "not_found", "conflict", "invalid", "needs_confirmation"]

UNAVAILABLE_MESSAGE = (
    "The booking system is not responding right now. Apologise briefly, then offer to "
    "take a message (name, phone number and what they need) so the front desk can call "
    "back, or offer to end the call."
)


class ToolFailure(Exception):  # noqa: N818 - a reportable outcome, not a programming error
    """A failure the model should explain to the caller. `message` is written for the model."""

    def __init__(self, message: str, *, kind: FailureKind) -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind


class SchedulingBackend(Protocol):
    """The subset of `SchedulingClient` the tools use; tests substitute a fake."""

    async def list_services(self) -> list[Service]: ...
    async def list_providers(self) -> list[Provider]: ...
    async def get_availability(
        self, service_id: str, day: dt.date, provider_id: str | None = None
    ) -> Availability: ...
    async def create_booking(self, booking: NewBooking, *, idempotency_key: str) -> Booking: ...
    async def get_booking(self, booking_id: str) -> Booking: ...
    async def find_bookings(self, phone: str) -> list[Booking]: ...
    async def cancel_booking(self, booking_id: str) -> Booking: ...
    async def reschedule_booking(
        self, booking_id: str, start: dt.datetime, provider_id: str | None = None
    ) -> Booking: ...


type ToolMethod[**P] = Callable[P, Coroutine[Any, Any, str]]


def instrumented[**P](name: str) -> Callable[[Callable[P, Awaitable[str]]], ToolMethod[P]]:
    """Log every tool call with its duration and outcome (never its arguments: PII)."""

    def decorate(fn: Callable[P, Awaitable[str]]) -> ToolMethod[P]:
        @functools.wraps(fn)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> str:
            started = time.perf_counter()
            outcome = "ok"
            try:
                return await fn(*args, **kwargs)
            except ToolFailure as exc:
                outcome = exc.kind
                raise
            except asyncio.CancelledError:
                outcome = "cancelled"  # e.g. the caller interrupted
                raise
            except Exception:
                outcome = "error"
                raise
            finally:
                logger.info(
                    "tool call",
                    extra={
                        "tool": name,
                        "outcome": outcome,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    },
                )

        return wrapper

    return decorate


class ReceptionistTools:
    def __init__(
        self,
        backend: SchedulingBackend,
        *,
        tz: ZoneInfo,
        message_sink: MessageSink,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
        new_idempotency_key: Callable[[], str] = lambda: uuid.uuid4().hex,
    ) -> None:
        self._backend = backend
        self._tz = tz
        self._messages = message_sink
        self._clock = clock
        self._new_key = new_idempotency_key
        self._services: list[Service] | None = None
        self._providers: list[Provider] | None = None
        # One idempotency key per distinct booking request in this call, so a repeated
        # tool call (say, after a timeout whose request actually succeeded) replays the
        # original booking instead of creating a second one.
        self._keys_by_request: dict[str, str] = {}
        self._request_by_booking: dict[str, str] = {}

    @instrumented("list_services")
    async def list_services(self) -> str:
        services = await self._load_services()
        listed = "; ".join(
            f"{s.name}, {s.duration_minutes} minutes"
            + (f" ({s.description})" if s.description else "")
            for s in services
        )
        return f"Services: {listed}."

    @instrumented("check_availability")
    async def check_availability(self, service: str, date: str, provider: str | None = None) -> str:
        chosen = await self._resolve_service(service)
        day = self._parse_date(date)
        clinician = await self._resolve_provider(provider, chosen) if provider else None
        try:
            availability = await self._backend.get_availability(
                chosen.id, day, clinician.id if clinician else None
            )
        except SchedulingError as exc:
            raise _failure(exc) from exc
        return self._describe_availability(availability, clinician)

    @instrumented("book_appointment")
    async def book_appointment(
        self,
        *,
        service: str,
        start: str,
        patient_name: str,
        phone: str,
        confirmed: bool,
        provider: str | None = None,
        notes: str | None = None,
    ) -> str:
        if not confirmed:
            raise ToolFailure(
                "Not booked yet. Read back the service, day and time, name and phone number, "
                "get a clear yes from the caller, then call this again with confirmed=true.",
                kind="needs_confirmation",
            )
        chosen = await self._resolve_service(service)
        clinician = await self._resolve_provider(provider, chosen) if provider else None
        request = NewBooking(
            service_id=chosen.id,
            start=self._parse_start(start),
            patient_name=_required(patient_name, "the caller's name"),
            patient_phone=self._check_phone(phone),
            provider_id=clinician.id if clinician else None,
            notes=notes.strip() if notes and notes.strip() else None,
        )
        fingerprint = _fingerprint(request)
        key = self._keys_by_request.get(fingerprint)
        if key is None:
            key = self._keys_by_request[fingerprint] = self._new_key()
        try:
            booking = await self._backend.create_booking(request, idempotency_key=key)
        except SchedulingError as exc:
            raise _failure(
                exc,
                slot_taken="That time was just taken. Check availability again and offer other "
                "times.",
            ) from exc
        self._request_by_booking[booking.id] = fingerprint
        return f"Booked. {self._describe_booking(booking)}"

    @instrumented("find_booking")
    async def find_booking(self, phone: str | None = None, reference: str | None = None) -> str:
        if reference and reference.strip():
            try:
                booking = await self._backend.get_booking(reference)
            except SchedulingError as exc:
                raise _failure(
                    exc,
                    not_found=f"No booking has the reference {reference!r}. Ask the caller to "
                    "repeat it, or look it up by phone number instead.",
                ) from exc
            status = "" if booking.status == "confirmed" else " This booking is cancelled."
            return f"Found: {self._describe_booking(booking)}{status}"
        if not phone or not phone.strip():
            raise ToolFailure(
                "Ask the caller for the phone number the booking was made under, or the "
                "booking reference.",
                kind="invalid",
            )
        try:
            bookings = await self._backend.find_bookings(self._check_phone(phone))
        except SchedulingError as exc:
            raise _failure(exc) from exc
        if not bookings:
            return (
                f"No upcoming appointments under the number ending {phone_digits(phone)}. "
                "Check the number with the caller, or offer to book a new appointment."
            )
        found = " ".join(f"{i}. {self._describe_booking(b)}" for i, b in enumerate(bookings, 1))
        return f"Upcoming appointments: {found}"

    @instrumented("cancel_booking")
    async def cancel_booking(self, booking_id: str, confirmed: bool) -> str:
        if not confirmed:
            raise ToolFailure(
                "Not cancelled yet. Read the appointment back to the caller, get a clear yes, "
                "then call this again with confirmed=true.",
                kind="needs_confirmation",
            )
        try:
            booking = await self._backend.cancel_booking(booking_id)
        except SchedulingError as exc:
            raise _failure(
                exc,
                not_found=f"No booking has the reference {booking_id!r}. Look it up by phone "
                "number first.",
            ) from exc
        self._forget_request(booking.id)
        return f"Cancelled. {self._describe_booking(booking)}"

    @instrumented("reschedule_booking")
    async def reschedule_booking(self, booking_id: str, new_start: str, confirmed: bool) -> str:
        if not confirmed:
            raise ToolFailure(
                "Not moved yet. Read back the old and new times, get a clear yes, then call "
                "this again with confirmed=true.",
                kind="needs_confirmation",
            )
        start = self._parse_start(new_start)
        try:
            booking = await self._backend.reschedule_booking(booking_id, start)
        except SchedulingError as exc:
            raise _failure(
                exc,
                not_found=f"No booking has the reference {booking_id!r}. Look it up by phone "
                "number first.",
                slot_taken="That new time is not available, and the original appointment is "
                "unchanged. Check availability again and offer other times.",
            ) from exc
        self._forget_request(booking.id)
        return f"Rescheduled. {self._describe_booking(booking)}"

    @instrumented("take_message")
    async def take_message(self, caller_name: str, phone: str, message: str) -> str:
        await self._messages.record(
            CallerMessage(
                caller_name=_required(caller_name, "the caller's name"),
                phone=self._check_phone(phone),
                message=_required(message, "what the message is about"),
                received_at=self._clock(),
            )
        )
        return (
            "Message recorded for the front desk. Tell the caller someone will call them back "
            "during opening hours."
        )

    # ---------------------------------------------------------------- resolution

    async def _load_services(self) -> list[Service]:
        if self._services is None:
            try:
                self._services = await self._backend.list_services()
            except SchedulingError as exc:
                raise _failure(exc) from exc
        return self._services

    async def _load_providers(self) -> list[Provider]:
        if self._providers is None:
            try:
                self._providers = await self._backend.list_providers()
            except SchedulingError as exc:
                raise _failure(exc) from exc
        return self._providers

    async def _resolve_service(self, text: str) -> Service:
        services = await self._load_services()
        wanted = _key(text)
        if wanted:
            for service in services:
                if wanted in (_key(service.id), _key(service.name)):
                    return service
            for service in services:  # "teeth cleaning", "a checkup please"
                if _key(service.id) in wanted or _key(service.name) in wanted:
                    return service
        names = ", ".join(s.name for s in services)
        raise ToolFailure(
            f"The clinic does not offer {text!r}. Available services: {names}.", kind="invalid"
        )

    async def _resolve_provider(self, text: str, service: Service) -> Provider:
        wanted = _key(re.sub(r"^\s*(dr\.?|doctor)\s+", "", text, flags=re.IGNORECASE))
        providers = await self._load_providers()
        matches = [p for p in providers if wanted and wanted in _provider_keys(p)]
        if len(matches) != 1:
            offering = ", ".join(p.name for p in providers if service.id in p.service_ids)
            raise ToolFailure(
                f"Could not identify the clinician {text!r}. {service.name} is offered by: "
                f"{offering}.",
                kind="invalid",
            )
        if service.id not in matches[0].service_ids:
            raise ToolFailure(
                f"{matches[0].name} does not do {service.name.lower()} appointments.",
                kind="invalid",
            )
        return matches[0]

    def _parse_date(self, text: str) -> dt.date:
        try:
            return dt.date.fromisoformat(text.strip())
        except ValueError:
            today = self._clock().astimezone(self._tz).date()
            raise ToolFailure(
                f"Dates must be YYYY-MM-DD. Today is {today.isoformat()} ({today:%A}).",
                kind="invalid",
            ) from None

    def _parse_start(self, text: str) -> dt.datetime:
        try:
            start = dt.datetime.fromisoformat(text.strip())
        except ValueError:
            raise ToolFailure(
                "Start times must be ISO 8601, exactly as check_availability lists them.",
                kind="invalid",
            ) from None
        return start if start.tzinfo else start.replace(tzinfo=self._tz)

    @staticmethod
    def _check_phone(phone: str) -> str:
        digits = re.sub(r"\D", "", phone)
        if len(digits) < 10 or len(digits) > 15:
            raise ToolFailure(
                "That phone number looks incomplete. Ask for the full number, including the "
                "area code.",
                kind="invalid",
            )
        return phone.strip()

    def _forget_request(self, booking_id: str) -> None:
        if (fingerprint := self._request_by_booking.pop(booking_id, None)) is not None:
            self._keys_by_request.pop(fingerprint, None)

    # ------------------------------------------------------------------ wording

    def _describe_booking(self, booking: Booking) -> str:
        return (
            f"Reference {booking.id} (read it as {spelled(booking.id)}): "
            f"{booking.service.name} with {booking.provider.name} on "
            f"{spoken_datetime(booking.start, self._tz)}, for {booking.patient_name}, "
            f"phone ending {phone_digits(booking.patient_phone)}."
        )

    def _describe_availability(self, availability: Availability, clinician: Provider | None) -> str:
        day = spoken_date(availability.date)
        service = availability.service
        who = f" with {clinician.name}" if clinician else ""
        if not availability.is_open:
            return f"The clinic is closed on {day}. Suggest another day."
        if not availability.slots:
            return (
                f"No {service.name.lower()} openings{who} are left on {day}. Suggest another day."
            )
        local = [slot.start.astimezone(self._tz) for slot in availability.slots]
        header = (
            f"{service.name} ({service.duration_minutes} minutes){who} openings on {day}, "
            "in clinic time."
        )
        footer = "Offer the caller two or three of these, not the whole list."
        offsets = {start.strftime("%z") for start in local}
        if len(offsets) > 1:  # only on a day the clocks change during opening hours
            return "\n".join([header, *(s.isoformat() for s in local), footer])
        groups = _by_part_of_day(local)
        lines = [f"{label}: {', '.join(times)}" for label, times in groups if times]
        offset = local[0].isoformat()[-6:]
        how = f"To book, pass start as {availability.date.isoformat()}T<HH:MM>:00{offset}."
        return "\n".join([header, *lines, how, footer])


def _failure(
    exc: SchedulingError, *, not_found: str | None = None, slot_taken: str | None = None
) -> ToolFailure:
    """Translate a client error into guidance for the model. API messages are written for
    people, so they are passed through rather than reworded."""
    if isinstance(exc, NotFoundError):
        return ToolFailure(not_found or exc.message, kind="not_found")
    if isinstance(exc, ConflictError):
        taken = slot_taken if exc.code == "slot_unavailable" else None
        return ToolFailure(taken or exc.message, kind="conflict")
    if isinstance(exc, InvalidRequestError):
        return ToolFailure(f"The booking system rejected that: {exc.message}", kind="invalid")
    if not isinstance(exc, SchedulingUnavailableError):
        logger.error("unexpected scheduling api error", exc_info=exc)
    return ToolFailure(UNAVAILABLE_MESSAGE, kind="unavailable")


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _provider_keys(provider: Provider) -> set[str]:
    words = [w for w in re.split(r"[\s.]+", provider.name.lower()) if w and w != "dr"]
    return {_key(provider.id), _key(provider.name), _key(" ".join(words)), *map(_key, words)}


def _required(value: str, what: str) -> str:
    if not value or not value.strip():
        raise ToolFailure(f"Ask the caller for {what} first.", kind="invalid")
    return value.strip()


def _fingerprint(request: NewBooking) -> str:
    payload = request.model_dump(mode="json")
    payload["patient_name"] = payload["patient_name"].lower()
    payload["patient_phone"] = re.sub(r"\D", "", payload["patient_phone"])
    return json.dumps(payload, sort_keys=True)


def _by_part_of_day(starts: Sequence[dt.datetime]) -> list[tuple[str, list[str]]]:
    parts: list[tuple[str, list[str]]] = [("Morning", []), ("Afternoon", []), ("Evening", [])]
    for start in starts:
        index = 0 if start.hour < 12 else 1 if start.hour < 17 else 2
        parts[index][1].append(f"{start:%H:%M}")
    return parts
