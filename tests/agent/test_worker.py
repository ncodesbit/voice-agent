from __future__ import annotations

from typing import Any

import httpx
import pytest

from receptionist.config import AgentSettings
from receptionist.scheduling import RetryPolicy, SchedulingClient
from receptionist.worker import load_clinic_context

CLINIC = {
    "name": "Maple Street Dental",
    "timezone": "America/Vancouver",
    "slot_minutes": 15,
    "min_notice_minutes": 60,
    "booking_horizon_days": 90,
    "opening_hours": [
        {"weekday": 0, "weekday_name": "Monday", "opens": "09:00:00", "closes": "17:00:00"}
    ],
}


def settings(**values: Any) -> AgentSettings:
    return AgentSettings(_env_file=None, **values)


def client_answering(response: httpx.Response) -> SchedulingClient:
    async def no_sleep(_: float) -> None:
        return None

    return SchedulingClient(
        "http://scheduling.test",
        transport=httpx.MockTransport(lambda _: response),
        retry=RetryPolicy(max_retries=0),
        sleep=no_sleep,
    )


async def test_clinic_context_comes_from_the_api() -> None:
    client = client_answering(httpx.Response(200, json=CLINIC))

    clinic = await load_clinic_context(client, settings())

    assert clinic.tz.key == "America/Vancouver"
    assert clinic.opening_hours == "Monday, 9 AM to 5 PM; closed Tuesday to Sunday"


async def test_falls_back_to_configuration_when_the_api_is_down() -> None:
    client = client_answering(httpx.Response(503))

    clinic = await load_clinic_context(client, settings(clinic_name="Test Clinic"))

    assert (clinic.name, clinic.tz.key, clinic.opening_hours) == (
        "Test Clinic",
        "America/Toronto",
        None,
    )


def test_settings_defaults_favour_latency() -> None:
    defaults = settings()

    assert defaults.llm_model == "claude-opus-5-5"
    assert defaults.llm_effort == "low"
    assert defaults.preemptive_generation is True


@pytest.mark.parametrize("blank", ["", "none", "default"])
def test_blank_effort_leaves_it_to_the_model(blank: str) -> None:
    assert settings(llm_effort=blank).llm_effort is None


def test_rejects_unknown_effort_and_timezone() -> None:
    with pytest.raises(ValueError, match="llm_effort"):
        settings(llm_effort="turbo")
    with pytest.raises(ValueError, match="unknown IANA timezone"):
        settings(clinic_timezone="Mars/Olympus_Mons")
