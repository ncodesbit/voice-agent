from __future__ import annotations

import datetime as dt

import pytest

from receptionist.prompts import ClinicContext, build_instructions
from receptionist.scheduling import OpeningHours
from receptionist.speech import (
    describe_opening_hours,
    phone_digits,
    spelled,
    spoken_datetime,
    spoken_time,
)
from tests.agent.fakes import NOW, TORONTO

NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def hours(weekday: int, opens: int, closes: int) -> OpeningHours:
    return OpeningHours(
        weekday=weekday,
        weekday_name=NAMES[weekday],
        opens=dt.time(opens),
        closes=dt.time(closes),
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (dt.time(9, 0), "9 AM"),
        (dt.time(9, 45), "9:45 AM"),
        (dt.time(12, 0), "12 PM"),
        (dt.time(0, 30), "12:30 AM"),
        (dt.time(17, 5), "5:05 PM"),
    ],
)
def test_spoken_time(value: dt.time, expected: str) -> None:
    assert spoken_time(value) == expected


def test_spoken_datetime_converts_to_clinic_time() -> None:
    assert spoken_datetime(NOW, TORONTO) == "Monday, December 7 at 10 AM"


def test_references_and_phone_numbers_are_speakable() -> None:
    assert spelled("K7Q4MP") == "K, 7, Q, 4, M, P"
    assert phone_digits("+1 (416) 555-0142") == "0142"


def test_opening_hours_collapse_into_one_sentence() -> None:
    weekly = [
        *(hours(day, 9, 12) for day in (0, 1, 2, 3, 4)),
        *(hours(day, 13, 17) for day in (0, 1, 2, 4)),
        hours(3, 13, 19),
        hours(5, 9, 13),
    ]

    assert describe_opening_hours(weekly) == (
        "Monday to Wednesday and Friday, 9 AM to 12 PM and 1 PM to 5 PM; "
        "Thursday, 9 AM to 12 PM and 1 PM to 7 PM; Saturday, 9 AM to 1 PM; closed Sunday"
    )


def test_two_adjacent_days_are_listed_not_ranged() -> None:
    assert describe_opening_hours([hours(5, 9, 13), hours(6, 9, 13)]) == (
        "Saturday and Sunday, 9 AM to 1 PM; closed Monday to Friday"
    )


class TestInstructions:
    def test_injects_todays_date_and_clinic_timezone(self) -> None:
        clinic = ClinicContext(name="Maple Street Dental", tz=TORONTO, opening_hours="daily")

        text = build_instructions(clinic, NOW)

        assert "virtual receptionist for Maple Street Dental" in text
        assert "Today is Monday, December 7, 2026, and it is 10 AM at the clinic." in text
        assert "Clinic timezone: America/Toronto." in text
        assert "Opening hours: daily." in text

    def test_says_not_to_guess_hours_when_they_are_unknown(self) -> None:
        clinic = ClinicContext(name="Maple Street Dental", tz=TORONTO, opening_hours=None)

        assert "do not guess them" in build_instructions(clinic, NOW)

    def test_is_deterministic_for_prompt_caching(self) -> None:
        clinic = ClinicContext(name="Maple Street Dental", tz=TORONTO, opening_hours=None)

        assert build_instructions(clinic, NOW) == build_instructions(clinic, NOW)
