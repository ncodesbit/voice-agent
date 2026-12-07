"""Transactional booking operations on top of the pure availability rules."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scheduling_api.availability import (
    OpeningInterval,
    candidate_starts,
    free_providers,
    occupied_cells,
)
from scheduling_api.clock import Clock
from scheduling_api.config import Settings
from scheduling_api.errors import (
    BookingNotActiveError,
    BookingNotFoundError,
    DateOutOfRangeError,
    IdempotencyKeyReusedError,
    InvalidSlotError,
    ProviderNotFoundError,
    ProviderServiceMismatchError,
    ServiceNotFoundError,
    SlotUnavailableError,
)
from scheduling_api.models import (
    Booking,
    BookingStatus,
    IdempotencyRecord,
    OpeningHours,
    Provider,
    Service,
    SlotClaim,
)

logger = logging.getLogger(__name__)

# A write can lose a race (unique-key violation on a slot cell). Re-running it re-reads
# the current claims, so the retry either succeeds with another free provider or fails
# with a clean 409. Three attempts is plenty for a single clinic's write volume.
_MAX_WRITE_ATTEMPTS = 3

_BOOKING_ID_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L: easy to read aloud
_BOOKING_ID_LENGTH = 6
_BOOKING_ID_NOISE = re.compile(r"[\s\-]")


def new_booking_id() -> str:
    return "".join(secrets.choice(_BOOKING_ID_ALPHABET) for _ in range(_BOOKING_ID_LENGTH))


def normalize_booking_id(raw: str) -> str:
    return _BOOKING_ID_NOISE.sub("", raw).upper()


@dataclass(frozen=True, slots=True)
class ClinicPolicy:
    name: str
    tz: ZoneInfo
    step: timedelta
    buffer: timedelta
    min_notice: timedelta
    horizon_days: int

    @classmethod
    def from_settings(cls, settings: Settings) -> ClinicPolicy:
        return cls(
            name=settings.clinic_name,
            tz=settings.tz,
            step=timedelta(minutes=settings.slot_minutes),
            buffer=timedelta(minutes=settings.buffer_minutes),
            min_notice=timedelta(minutes=settings.min_notice_minutes),
            horizon_days=settings.booking_horizon_days,
        )


@dataclass(frozen=True, slots=True)
class Slot:
    start: datetime
    end: datetime
    provider_ids: list[str]


@dataclass(frozen=True, slots=True)
class Availability:
    service: Service
    day: date
    is_open: bool
    slots: list[Slot]


class BookingService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        policy: ClinicPolicy,
        clock: Clock,
        id_factory: Callable[[], str] = new_booking_id,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._policy = policy
        self._clock = clock
        self._new_id = id_factory

    @property
    def policy(self) -> ClinicPolicy:
        return self._policy

    # ----------------------------------------------------------------- reference data

    async def opening_hours(self) -> list[OpeningHours]:
        async with self._sessionmaker() as session:
            rows = await session.scalars(
                select(OpeningHours).order_by(OpeningHours.weekday, OpeningHours.opens_at)
            )
            return list(rows)

    async def list_services(self) -> list[Service]:
        async with self._sessionmaker() as session:
            return list(await session.scalars(select(Service).order_by(Service.duration_minutes)))

    async def list_providers(self) -> list[Provider]:
        async with self._sessionmaker() as session:
            return list(await session.scalars(select(Provider).order_by(Provider.id)))

    # ------------------------------------------------------------------- availability

    async def availability(
        self, service_id: str, day: date, provider_id: str | None = None
    ) -> Availability:
        self._check_day_in_range(day)
        async with self._sessionmaker() as session:
            service = await self._get_service(session, service_id)
            providers = await self._eligible_providers(session, service, provider_id)
            intervals = await self._intervals(session, day)
            starts = self._bookable_starts(day, intervals, service)
            if not starts:
                return Availability(service, day, is_open=bool(intervals), slots=[])

            duration = timedelta(minutes=service.duration_minutes)
            provider_ids = [provider.id for provider in providers]
            claimed = await self._claims_between(
                session,
                provider_ids,
                starts[0],
                starts[-1] + duration + self._policy.buffer + self._policy.step,
            )

        slots: list[Slot] = []
        for start in starts:
            free = free_providers(
                start,
                duration=duration,
                buffer=self._policy.buffer,
                step=self._policy.step,
                provider_ids=provider_ids,
                claimed=claimed,
            )
            if free:
                slots.append(Slot(start=start, end=start + duration, provider_ids=free))
        return Availability(service, day, is_open=True, slots=slots)

    # ----------------------------------------------------------------------- bookings

    async def create_booking(
        self,
        *,
        service_id: str,
        start: datetime,
        patient_name: str,
        patient_phone: str,
        provider_id: str | None = None,
        notes: str | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[Booking, bool]:
        """Create a booking. Returns (booking, replayed); replayed is True for a retry."""
        start = start.astimezone(UTC)
        fingerprint = _fingerprint(
            service_id=service_id,
            start=start.isoformat(),
            patient_name=patient_name,
            patient_phone=patient_phone,
            provider_id=provider_id,
            notes=notes,
        )
        if idempotency_key is not None:
            replay = await self._replay(idempotency_key, fingerprint)
            if replay is not None:
                return replay, True

        for attempt in range(1, _MAX_WRITE_ATTEMPTS + 1):
            try:
                async with self._sessionmaker() as session, session.begin():
                    service = await self._get_service(session, service_id)
                    providers = await self._eligible_providers(session, service, provider_id)
                    await self._validate_start(session, start, service)
                    provider = await self._first_free_provider(session, start, service, providers)
                    now = self._clock()
                    booking = Booking(
                        id=self._new_id(),
                        service=service,
                        provider=provider,
                        patient_name=patient_name,
                        patient_phone=patient_phone,
                        start_at=start,
                        end_at=start + timedelta(minutes=service.duration_minutes),
                        status=BookingStatus.CONFIRMED,
                        notes=notes,
                        created_at=now,
                        updated_at=now,
                        cancelled_at=None,
                    )
                    session.add(booking)
                    session.add_all(self._claims_for(booking))
                    if idempotency_key is not None:
                        session.add(
                            IdempotencyRecord(
                                key=idempotency_key,
                                request_hash=fingerprint,
                                booking=booking,
                                created_at=now,
                            )
                        )
            except IntegrityError:
                # Lost a race: either the same idempotency key committed first (replay
                # it) or another booking took a cell we needed (re-read and retry).
                if idempotency_key is not None:
                    replay = await self._replay(idempotency_key, fingerprint)
                    if replay is not None:
                        return replay, True
                logger.info("booking write conflict", extra={"attempt": attempt})
                continue
            logger.info(
                "booking created",
                extra={"booking_id": booking.id, "service_id": service_id},
            )
            return booking, False
        raise SlotUnavailableError("That time was just taken. Please choose another time.")

    async def get_booking(self, booking_id: str) -> Booking:
        async with self._sessionmaker() as session:
            return await self._get_booking(session, booking_id)

    async def find_bookings(
        self, phone: str, *, include_past: bool = False, include_cancelled: bool = False
    ) -> list[Booking]:
        query = select(Booking).where(Booking.patient_phone == phone).order_by(Booking.start_at)
        if not include_past:
            query = query.where(Booking.end_at > self._clock())
        if not include_cancelled:
            query = query.where(Booking.status == BookingStatus.CONFIRMED)
        async with self._sessionmaker() as session:
            return list(await session.scalars(query))

    async def cancel_booking(self, booking_id: str) -> Booking:
        """Cancel a booking. Cancelling an already-cancelled booking is a no-op."""
        async with self._sessionmaker() as session, session.begin():
            booking = await self._get_booking(session, booking_id)
            if booking.status is BookingStatus.CANCELLED:
                return booking
            now = self._clock()
            if booking.start_at <= now:
                raise BookingNotActiveError("This appointment has already started or passed.")
            booking.status = BookingStatus.CANCELLED
            booking.cancelled_at = now
            booking.updated_at = now
            await session.execute(delete(SlotClaim).where(SlotClaim.booking_id == booking.id))
        logger.info("booking cancelled", extra={"booking_id": booking.id})
        return booking

    async def reschedule_booking(
        self, booking_id: str, *, start: datetime, provider_id: str | None = None
    ) -> Booking:
        """Move a booking in one transaction: on any failure the original slot is kept.

        Retrying with the same target is harmless: the booking's own cells are released
        before the new ones are checked, so moving to where it already is succeeds.
        """
        start = start.astimezone(UTC)
        for attempt in range(1, _MAX_WRITE_ATTEMPTS + 1):
            try:
                async with self._sessionmaker() as session, session.begin():
                    booking = await self._get_booking(session, booking_id)
                    now = self._clock()
                    if booking.status is BookingStatus.CANCELLED:
                        raise BookingNotActiveError("This appointment was cancelled.")
                    if booking.start_at <= now:
                        raise BookingNotActiveError(
                            "This appointment has already started or passed."
                        )
                    providers = await self._eligible_providers(
                        session, booking.service, provider_id
                    )
                    if provider_id is None:  # keep the same clinician when possible
                        providers.sort(key=lambda p: p.id != booking.provider_id)
                    await self._validate_start(session, start, booking.service)
                    await session.execute(
                        delete(SlotClaim).where(SlotClaim.booking_id == booking.id)
                    )
                    provider = await self._first_free_provider(
                        session, start, booking.service, providers
                    )
                    booking.provider = provider
                    booking.start_at = start
                    booking.end_at = start + timedelta(minutes=booking.service.duration_minutes)
                    booking.updated_at = now
                    session.add_all(self._claims_for(booking))
            except IntegrityError:
                logger.info("reschedule write conflict", extra={"attempt": attempt})
                continue
            logger.info("booking rescheduled", extra={"booking_id": booking.id})
            return booking
        raise SlotUnavailableError("That time was just taken. Please choose another time.")

    # -------------------------------------------------------------------- internals

    def _today(self) -> date:
        return self._clock().astimezone(self._policy.tz).date()

    def _check_day_in_range(self, day: date) -> None:
        today = self._today()
        if day < today:
            raise DateOutOfRangeError(f"{day.isoformat()} is in the past.")
        if day > today + timedelta(days=self._policy.horizon_days):
            raise DateOutOfRangeError(
                f"Bookings open at most {self._policy.horizon_days} days ahead."
            )

    def _bookable_starts(
        self, day: date, intervals: Sequence[OpeningInterval], service: Service
    ) -> list[datetime]:
        earliest = self._clock() + self._policy.min_notice
        starts = candidate_starts(
            day=day,
            intervals=intervals,
            tz=self._policy.tz,
            duration=timedelta(minutes=service.duration_minutes),
            step=self._policy.step,
        )
        return [start for start in starts if start >= earliest]

    async def _validate_start(
        self, session: AsyncSession, start: datetime, service: Service
    ) -> None:
        day = start.astimezone(self._policy.tz).date()
        self._check_day_in_range(day)
        intervals = await self._intervals(session, day)
        on_grid = candidate_starts(
            day=day,
            intervals=intervals,
            tz=self._policy.tz,
            duration=timedelta(minutes=service.duration_minutes),
            step=self._policy.step,
        )
        if start not in on_grid:
            raise InvalidSlotError(
                "That is not a bookable start time. Appointments start on the "
                f"{int(self._policy.step.total_seconds() // 60)}-minute grid and must finish "
                "within opening hours."
            )
        if start < self._clock() + self._policy.min_notice:
            minutes = int(self._policy.min_notice.total_seconds() // 60)
            raise InvalidSlotError(f"Appointments need at least {minutes} minutes' notice.")

    async def _intervals(self, session: AsyncSession, day: date) -> list[OpeningInterval]:
        rows = await session.scalars(
            select(OpeningHours).where(OpeningHours.weekday == day.weekday())
        )
        return [OpeningInterval(row.opens_at, row.closes_at) for row in rows]

    async def _get_service(self, session: AsyncSession, service_id: str) -> Service:
        service = await session.get(Service, service_id.strip().lower())
        if service is None:
            raise ServiceNotFoundError(f"Unknown service {service_id!r}.")
        return service

    async def _eligible_providers(
        self, session: AsyncSession, service: Service, provider_id: str | None
    ) -> list[Provider]:
        if provider_id is not None:
            provider = await session.get(Provider, provider_id.strip().lower())
            if provider is None:
                raise ProviderNotFoundError(f"Unknown provider {provider_id!r}.")
            if not provider.offers(service.id):
                raise ProviderServiceMismatchError(
                    f"{provider.name} does not offer {service.name.lower()} appointments."
                )
            return [provider]
        providers = await session.scalars(select(Provider).order_by(Provider.id))
        return [provider for provider in providers if provider.offers(service.id)]

    async def _first_free_provider(
        self,
        session: AsyncSession,
        start: datetime,
        service: Service,
        providers: Sequence[Provider],
    ) -> Provider:
        duration = timedelta(minutes=service.duration_minutes)
        cells = occupied_cells(
            start, start + duration, buffer=self._policy.buffer, step=self._policy.step
        )
        rows = await session.execute(
            select(SlotClaim.provider_id, SlotClaim.slot_start).where(
                SlotClaim.provider_id.in_([provider.id for provider in providers]),
                SlotClaim.slot_start.in_(cells),
            )
        )
        claimed: dict[str, set[datetime]] = {}
        for claim_provider, slot_start in rows:
            claimed.setdefault(claim_provider, set()).add(slot_start)
        free = free_providers(
            start,
            duration=duration,
            buffer=self._policy.buffer,
            step=self._policy.step,
            provider_ids=[provider.id for provider in providers],
            claimed=claimed,
        )
        if not free:
            raise SlotUnavailableError("That time is no longer available.")
        return next(provider for provider in providers if provider.id == free[0])

    async def _claims_between(
        self,
        session: AsyncSession,
        provider_ids: Sequence[str],
        window_start: datetime,
        window_end: datetime,
    ) -> dict[str, set[datetime]]:
        rows = await session.execute(
            select(SlotClaim.provider_id, SlotClaim.slot_start).where(
                SlotClaim.provider_id.in_(provider_ids),
                SlotClaim.slot_start >= window_start,
                SlotClaim.slot_start < window_end,
            )
        )
        claimed: dict[str, set[datetime]] = {}
        for provider_id, slot_start in rows:
            claimed.setdefault(provider_id, set()).add(slot_start)
        return claimed

    def _claims_for(self, booking: Booking) -> list[SlotClaim]:
        return [
            SlotClaim(provider_id=booking.provider.id, slot_start=cell, booking=booking)
            for cell in occupied_cells(
                booking.start_at,
                booking.end_at,
                buffer=self._policy.buffer,
                step=self._policy.step,
            )
        ]

    async def _get_booking(self, session: AsyncSession, booking_id: str) -> Booking:
        booking = await session.get(Booking, normalize_booking_id(booking_id))
        if booking is None:
            raise BookingNotFoundError(f"No booking with reference {booking_id!r}.")
        return booking

    async def _replay(self, key: str, fingerprint: str) -> Booking | None:
        async with self._sessionmaker() as session:
            record = await session.get(IdempotencyRecord, key)
            if record is None:
                return None
            if record.request_hash != fingerprint:
                raise IdempotencyKeyReusedError(
                    "This Idempotency-Key was already used with a different request."
                )
            return await self._get_booking(session, record.booking_id)


def _fingerprint(**fields: Any) -> str:
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
