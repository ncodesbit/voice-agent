from __future__ import annotations

from datetime import datetime, time
from enum import StrEnum

from sqlalchemy import CheckConstraint, Column, Enum, ForeignKey, String, Table
from sqlalchemy.orm import Mapped, mapped_column, relationship

from scheduling_api.db import Base, UTCDateTime

provider_services = Table(
    "provider_services",
    Base.metadata,
    Column("provider_id", ForeignKey("providers.id"), primary_key=True),
    Column("service_id", ForeignKey("services.id"), primary_key=True),
)


class Service(Base):
    __tablename__ = "services"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    duration_minutes: Mapped[int]
    description: Mapped[str] = mapped_column(String(200))


class Provider(Base):
    __tablename__ = "providers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    title: Mapped[str] = mapped_column(String(80))
    services: Mapped[list[Service]] = relationship(
        secondary=provider_services, lazy="selectin", order_by=Service.id
    )

    def offers(self, service_id: str) -> bool:
        return any(service.id == service_id for service in self.services)


class OpeningHours(Base):
    """One opening interval on a weekday. Several rows per weekday model a lunch break."""

    __tablename__ = "opening_hours"
    __table_args__ = (
        CheckConstraint("weekday BETWEEN 0 AND 6", name="weekday_range"),
        CheckConstraint("opens_at < closes_at", name="opens_before_closes"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    weekday: Mapped[int]  # Monday == 0, matching date.weekday()
    opens_at: Mapped[time]
    closes_at: Mapped[time]


class BookingStatus(StrEnum):
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"


class Booking(Base):
    __tablename__ = "bookings"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    service_id: Mapped[str] = mapped_column(ForeignKey("services.id"))
    provider_id: Mapped[str] = mapped_column(ForeignKey("providers.id"))
    patient_name: Mapped[str] = mapped_column(String(100))
    patient_phone: Mapped[str] = mapped_column(String(20), index=True)
    start_at: Mapped[datetime] = mapped_column(UTCDateTime)
    end_at: Mapped[datetime] = mapped_column(UTCDateTime)
    status: Mapped[BookingStatus] = mapped_column(
        Enum(
            BookingStatus,
            native_enum=False,
            length=16,
            values_callable=lambda members: [member.value for member in members],
        )
    )
    notes: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    cancelled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    service: Mapped[Service] = relationship(lazy="joined")
    provider: Mapped[Provider] = relationship(lazy="joined")


class SlotClaim(Base):
    """A provider's grid cell held by a booking.

    Every confirmed booking claims the cells covering its appointment plus the cleanup
    buffer. The composite primary key makes double-booking a constraint violation, so
    the database, not just application code, guarantees a provider is never in two
    places at once, even under concurrent writers.
    """

    __tablename__ = "slot_claims"

    provider_id: Mapped[str] = mapped_column(ForeignKey("providers.id"), primary_key=True)
    slot_start: Mapped[datetime] = mapped_column(UTCDateTime, primary_key=True)
    booking_id: Mapped[str] = mapped_column(
        ForeignKey("bookings.id", ondelete="CASCADE"), index=True
    )
    # Declared so the unit of work inserts the booking before its claims.
    booking: Mapped[Booking] = relationship(lazy="raise")


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    booking_id: Mapped[str] = mapped_column(ForeignKey("bookings.id"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    booking: Mapped[Booking] = relationship(lazy="raise")
