"""Formatting for text that will be read aloud by a TTS voice."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from itertools import groupby
from zoneinfo import ZoneInfo

from receptionist.scheduling.models import OpeningHours

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def spoken_date(day: dt.date) -> str:
    """'Tuesday, December 8' (the year is implied for near-term appointments)."""
    return f"{day:%A}, {day:%B} {day.day}"


def spoken_time(value: dt.time | dt.datetime) -> str:
    """'9 AM', '9:45 AM', '12 PM'. Whole hours drop the minutes, as people say them."""
    hour = value.hour % 12 or 12
    suffix = "AM" if value.hour < 12 else "PM"
    return f"{hour} {suffix}" if value.minute == 0 else f"{hour}:{value.minute:02d} {suffix}"


def spoken_datetime(moment: dt.datetime, tz: ZoneInfo) -> str:
    local = moment.astimezone(tz)
    return f"{spoken_date(local.date())} at {spoken_time(local)}"


def spelled(text: str) -> str:
    """'K7Q' -> 'K, 7, Q': makes TTS read references one character at a time."""
    return ", ".join(text)


def phone_digits(phone: str) -> str:
    """Last four digits, for confirming a number without reading it all back."""
    digits = "".join(ch for ch in phone if ch.isdigit())
    return digits[-4:]


def describe_opening_hours(hours: Sequence[OpeningHours]) -> str:
    """Collapse weekly hours into one sentence, grouping days with identical hours.

    e.g. 'Monday to Wednesday and Friday, 9 AM to 12 PM and 1 PM to 5 PM;
    Thursday, 9 AM to 12 PM and 1 PM to 7 PM; Saturday, 9 AM to 1 PM; closed Sunday'.
    """
    by_day: dict[int, str] = {}
    for weekday, rows in groupby(
        sorted(hours, key=lambda h: (h.weekday, h.opens)), lambda h: h.weekday
    ):
        by_day[weekday] = " and ".join(
            f"{spoken_time(row.opens)} to {spoken_time(row.closes)}" for row in rows
        )

    groups: dict[str, list[int]] = {}
    for weekday in range(7):
        if weekday in by_day:
            groups.setdefault(by_day[weekday], []).append(weekday)
    parts = [f"{_day_list(days)}, {span}" for span, days in groups.items()]
    closed = [weekday for weekday in range(7) if weekday not in by_day]
    if closed:
        parts.append(f"closed {_day_list(closed)}")
    return "; ".join(parts)


def _day_list(days: Iterable[int]) -> str:
    runs: list[str] = []
    ordered = sorted(days)
    start = prev = ordered[0]
    for day in [*ordered[1:], None]:
        if day is not None and day == prev + 1:
            prev = day
            continue
        if prev - start >= 2:
            runs.append(f"{_WEEKDAYS[start]} to {_WEEKDAYS[prev]}")
        else:
            runs.extend(_WEEKDAYS[d] for d in range(start, prev + 1))
        if day is not None:
            start = prev = day
    return runs[0] if len(runs) == 1 else ", ".join(runs[:-1]) + " and " + runs[-1]
