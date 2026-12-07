"""Pure scheduling arithmetic: no I/O, no ORM, easy to test exhaustively.

Conventions:
* Opening hours are wall-clock times in the clinic's timezone.
* Everything returned is an aware UTC datetime.
* A booking occupies grid *cells* (one per slot step) from its start until its end
  plus the cleanup buffer, rounded up to the grid. Two bookings for the same provider
  conflict exactly when their cell sets intersect, and the database enforces that with
  a unique key on (provider, cell).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True, slots=True)
class OpeningInterval:
    opens: time
    closes: time


def local_to_utc(day: date, wall_time: time, tz: ZoneInfo) -> datetime | None:
    """Convert a local wall-clock time to UTC, or None if it falls in a DST gap.

    Ambiguous times (the repeated hour when clocks fall back) resolve to the first
    occurrence, which is zoneinfo's default (fold=0).
    """
    local = datetime.combine(day, wall_time, tzinfo=tz)
    as_utc = local.astimezone(UTC)
    if as_utc.astimezone(tz).replace(tzinfo=None) != local.replace(tzinfo=None):
        return None
    return as_utc


def candidate_starts(
    *,
    day: date,
    intervals: Iterable[OpeningInterval],
    tz: ZoneInfo,
    duration: timedelta,
    step: timedelta,
) -> list[datetime]:
    """Start times on the clinic's local grid where `duration` fits inside an interval.

    The fit is checked in elapsed (UTC) time, so an appointment can never end after
    closing even on a day when the clocks change.
    """
    step_minutes = int(step.total_seconds() // 60)
    starts: list[datetime] = []
    for interval in sorted(intervals, key=lambda iv: iv.opens):
        closes_utc = local_to_utc(day, interval.closes, tz)
        if closes_utc is None:  # closing time inside a DST gap: use the instant after it
            closes_utc = datetime.combine(day, interval.closes, tzinfo=tz).astimezone(UTC)
        minute = _ceil_to(interval.opens.hour * 60 + interval.opens.minute, step_minutes)
        end_minute = interval.closes.hour * 60 + interval.closes.minute
        while minute < end_minute:
            start_utc = local_to_utc(day, time(minute // 60, minute % 60), tz)
            if start_utc is not None and start_utc + duration <= closes_utc:
                starts.append(start_utc)
            minute += step_minutes
    return starts


def occupied_cells(
    start: datetime, end: datetime, *, buffer: timedelta, step: timedelta
) -> list[datetime]:
    """Grid cells a booking holds: [start, ceil(end + buffer)) in `step` increments."""
    held = end + buffer - start
    count = -(-held // step)  # ceiling division of timedeltas
    return [start + i * step for i in range(count)]


def free_providers(
    start: datetime,
    *,
    duration: timedelta,
    buffer: timedelta,
    step: timedelta,
    provider_ids: Sequence[str],
    claimed: Mapping[str, set[datetime]],
) -> list[str]:
    """Providers (in the given order) with every cell needed for this start unclaimed."""
    cells = occupied_cells(start, start + duration, buffer=buffer, step=step)
    return [
        provider_id
        for provider_id in provider_ids
        if claimed.get(provider_id, set()).isdisjoint(cells)
    ]


def _ceil_to(value: int, multiple: int) -> int:
    return -(-value // multiple) * multiple
