"""Pure slot arithmetic, including the DST edge cases that bite real schedulers."""

from __future__ import annotations

import itertools
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from scheduling_api.availability import (
    OpeningInterval,
    candidate_starts,
    free_providers,
    local_to_utc,
    occupied_cells,
)

TORONTO = ZoneInfo("America/Toronto")
STEP = timedelta(minutes=15)
CLINIC_DAY = (OpeningInterval(time(9), time(12)), OpeningInterval(time(13), time(17)))


def local_times(starts: list[datetime]) -> list[str]:
    return [start.astimezone(TORONTO).strftime("%H:%M") for start in starts]


def test_slots_fit_inside_each_interval_and_skip_lunch() -> None:
    starts = candidate_starts(
        day=date(2026, 12, 8),
        intervals=CLINIC_DAY,
        tz=TORONTO,
        duration=timedelta(minutes=30),
        step=STEP,
    )

    times = local_times(starts)
    assert times[0] == "09:00"
    assert "11:30" in times  # ends exactly at the lunch break
    assert "11:45" not in times  # would run into lunch
    assert "12:00" not in times
    assert times[-1] == "16:30"  # ends exactly at closing
    assert len(times) == 11 + 15


def test_longer_service_has_earlier_last_start() -> None:
    starts = candidate_starts(
        day=date(2026, 12, 8),
        intervals=CLINIC_DAY,
        tz=TORONTO,
        duration=timedelta(minutes=60),
        step=STEP,
    )

    times = local_times(starts)
    assert "11:00" in times
    assert "11:15" not in times
    assert times[-1] == "16:00"


def test_no_intervals_means_no_slots() -> None:
    assert (
        candidate_starts(day=date(2026, 12, 13), intervals=(), tz=TORONTO, duration=STEP, step=STEP)
        == []
    )


def test_spring_forward_gap_produces_no_phantom_slots() -> None:
    # 8 March 2026: clocks jump from 02:00 to 03:00 in Toronto.
    starts = candidate_starts(
        day=date(2026, 3, 8),
        intervals=(OpeningInterval(time(0), time(4)),),
        tz=TORONTO,
        duration=timedelta(minutes=30),
        step=STEP,
    )

    times = local_times(starts)
    assert not [t for t in times if t.startswith("02:")]
    assert times == [
        "00:00", "00:15", "00:30", "00:45", "01:00", "01:15", "01:30", "01:45",
        "03:00", "03:15", "03:30",
    ]  # fmt: skip
    # 01:45 EST + 30 minutes of real time is 03:15 EDT, still before closing.
    assert starts[7] == datetime(2026, 3, 8, 6, 45, tzinfo=UTC)


def test_fall_back_uses_first_occurrence_and_real_elapsed_time() -> None:
    # 1 November 2026: 01:00-01:59 happens twice in Toronto.
    starts = candidate_starts(
        day=date(2026, 11, 1),
        intervals=(OpeningInterval(time(0), time(3)),),
        tz=TORONTO,
        duration=timedelta(minutes=30),
        step=STEP,
    )

    one_am = next(s for s in starts if s.astimezone(TORONTO).strftime("%H:%M") == "01:00")
    assert one_am == datetime(2026, 11, 1, 5, 0, tzinfo=UTC)  # EDT, first occurrence
    # Closing (03:00 EST) is 08:00 UTC, so the last 30-minute start is 02:30 EST.
    assert starts[-1] == datetime(2026, 11, 1, 7, 30, tzinfo=UTC)


def test_regular_hours_shift_utc_offset_across_dst() -> None:
    friday = local_to_utc(date(2026, 3, 6), time(9), TORONTO)
    monday = local_to_utc(date(2026, 3, 9), time(9), TORONTO)

    assert friday == datetime(2026, 3, 6, 14, 0, tzinfo=UTC)
    assert monday == datetime(2026, 3, 9, 13, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("duration_minutes", "buffer_minutes", "expected_cells"),
    [
        (30, 10, 3),  # 40 minutes held -> rounds up to 45
        (45, 10, 4),  # 55 -> 60
        (60, 0, 4),  # exact fit, no rounding
        (30, 15, 3),  # 45 exactly
    ],
)
def test_occupied_cells_cover_appointment_plus_buffer(
    duration_minutes: int, buffer_minutes: int, expected_cells: int
) -> None:
    start = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)

    cells = occupied_cells(
        start,
        start + timedelta(minutes=duration_minutes),
        buffer=timedelta(minutes=buffer_minutes),
        step=STEP,
    )

    assert len(cells) == expected_cells
    assert cells[0] == start
    assert all(b - a == STEP for a, b in itertools.pairwise(cells))


def test_free_providers_respects_buffer_on_both_sides() -> None:
    nine = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)
    # An existing 30-minute booking at 09:00 plus a 10-minute buffer holds 09:00-09:45.
    held = occupied_cells(
        nine, nine + timedelta(minutes=30), buffer=timedelta(minutes=10), step=STEP
    )
    claimed = {"lee": set(held)}

    def free_at(minutes_after_nine: int) -> list[str]:
        return free_providers(
            nine + timedelta(minutes=minutes_after_nine),
            duration=timedelta(minutes=30),
            buffer=timedelta(minutes=10),
            step=STEP,
            provider_ids=["lee", "ortiz"],
            claimed=claimed,
        )

    assert free_at(30) == ["ortiz"]  # inside lee's cleanup buffer
    assert free_at(45) == ["lee", "ortiz"]
    # Booking *before* lee's appointment must leave room for its own buffer too:
    # 08:30 + 30 min + 10 min buffer runs to 09:10, overlapping the 09:00 booking.
    assert free_at(-30) == ["ortiz"]
