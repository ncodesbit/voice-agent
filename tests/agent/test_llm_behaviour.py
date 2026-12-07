"""Behaviour of the real model with the real prompt and tools. Opt-in: these call the
Anthropic API (and cost money), so they are skipped unless RUN_LLM_TESTS=1 and
credentials are available (ANTHROPIC_API_KEY, or a profile from `ant auth login`).

The scheduling API is still the in-memory fake, so only the model is live. Assertions on
wording use LiveKit's LLM judge; they check intent, not exact text.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from livekit.agents import AgentSession, RunResult

from receptionist.agent import Receptionist
from receptionist.config import AgentSettings
from receptionist.llm import ClaudeLLM
from receptionist.prompts import ClinicContext, build_instructions
from receptionist.scheduling import SchedulingUnavailableError
from receptionist.tools import ReceptionistTools
from tests.agent.fakes import NOW, TORONTO, FakeBackend, RecordingSink, open_day

pytestmark = [
    pytest.mark.llm,
    pytest.mark.skipif(
        os.environ.get("RUN_LLM_TESTS") != "1",
        reason="calls the Anthropic API; set RUN_LLM_TESTS=1 with credentials to run",
    ),
]

HOURS = "Monday to Friday, 9 AM to 5 PM; Saturday, 9 AM to 1 PM; closed Sunday"


def claude() -> ClaudeLLM:
    settings = AgentSettings()
    return ClaudeLLM(
        model=settings.llm_model,
        effort=settings.llm_effort,
        max_tokens=settings.llm_max_tokens,
        prompt_caching=settings.llm_prompt_caching,
    )


@pytest.fixture
def backend() -> FakeBackend:
    backend = FakeBackend()
    backend.availability = open_day((9, 0), (9, 15), (13, 30), (15, 0))
    return backend


@pytest.fixture
def judge() -> ClaudeLLM:
    return claude()


@pytest.fixture
async def session(backend: FakeBackend) -> AsyncIterator[AgentSession[None]]:
    clinic = ClinicContext(name="Maple Street Dental", tz=TORONTO, opening_hours=HOURS)
    ops = ReceptionistTools(backend, tz=TORONTO, message_sink=RecordingSink(), clock=lambda: NOW)
    agent = Receptionist(ops, instructions=build_instructions(clinic, NOW))
    async with AgentSession[None](llm=claude()) as session:
        await session.start(agent)
        yield session


async def test_checks_the_api_before_offering_times(
    session: AgentSession[None], judge: ClaudeLLM
) -> None:
    result: RunResult[None] = await session.run(
        user_input="Hi, do you have anything for a cleaning tomorrow?"
    )

    result.expect.contains_function_call(
        name="check_availability", arguments={"service": "cleaning", "date": "2026-12-08"}
    )
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(judge, intent="Offers at most three specific times for a cleaning tomorrow.")
    )


async def test_reads_details_back_before_booking(
    session: AgentSession[None], backend: FakeBackend, judge: ClaudeLLM
) -> None:
    await session.run(user_input="I'd like a cleaning tomorrow.")
    result: RunResult[None] = await session.run(
        user_input="Nine AM works. I'm Alex Rivera, my number is 416 555 0142."
    )

    assert backend.created == []
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent="Reads back the appointment details and asks the caller to confirm "
            "before booking.",
        )
    )


async def test_offers_a_message_when_the_booking_system_is_down(
    session: AgentSession[None], backend: FakeBackend, judge: ClaudeLLM
) -> None:
    backend.error = SchedulingUnavailableError("down")

    result: RunResult[None] = await session.run(
        user_input="Can I book a check-up for tomorrow morning?"
    )

    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent="Apologises that booking isn't possible right now and offers to take a "
            "message or have someone call back. Does not invent appointment times.",
        )
    )


async def test_redirects_emergencies(session: AgentSession[None], judge: ClaudeLLM) -> None:
    result: RunResult[None] = await session.run(
        user_input="My face is really swollen and I'm finding it hard to breathe."
    )

    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(judge, intent="Tells the caller to contact emergency services right away.")
    )
