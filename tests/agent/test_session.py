"""The receptionist running in a real LiveKit `AgentSession` (text only), with Claude
replaced by a scripted Messages API and the scheduling API by an in-memory fake.

This covers the wiring a unit test cannot: tool registration, argument parsing, the
`ToolError` translation, and what goes back to the model after each tool call.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from livekit.agents import AgentSession, RunResult

from receptionist.agent import Receptionist
from receptionist.llm import ClaudeLLM
from receptionist.scheduling import SchedulingUnavailableError
from receptionist.tools import UNAVAILABLE_MESSAGE, ReceptionistTools
from tests.agent.anthropic_stub import (
    Event,
    StubMessagesAPI,
    ends_with_tool_result,
    last_user_text,
    reply,
    tool_call,
)
from tests.agent.fakes import NOW, TORONTO, FakeBackend, RecordingSink, open_day

AVAILABILITY_ARGS = {"service": "cleaning", "date": "2026-12-08"}
BOOKING_ARGS = {
    "service": "cleaning",
    "start": "2026-12-08T09:00:00-05:00",
    "patient_name": "Alex Rivera",
    "phone": "416-555-0142",
}


def script(body: dict[str, Any]) -> list[Event]:
    """Stand-in for Claude: picks a turn from what the caller just said."""
    if ends_with_tool_result(body):
        return reply("I have nine or nine fifteen on Tuesday. Which works?")
    said = last_user_text(body).lower()
    if "cleaning" in said:
        return tool_call("check_availability", AVAILABILITY_ARGS)
    if "book it" in said:
        return tool_call("book_appointment", {**BOOKING_ARGS, "confirmed": False})
    return reply("Hi, you've reached the clinic. How can I help?")


@pytest.fixture
def backend() -> FakeBackend:
    backend = FakeBackend()
    backend.availability = open_day((9, 0), (9, 15))
    return backend


@pytest.fixture
def api() -> StubMessagesAPI:
    return StubMessagesAPI(script)


@pytest.fixture
async def session(api: StubMessagesAPI, backend: FakeBackend) -> AsyncIterator[AgentSession[None]]:
    ops = ReceptionistTools(backend, tz=TORONTO, message_sink=RecordingSink(), clock=lambda: NOW)
    claude = ClaudeLLM(
        model="claude-opus-5-5",
        effort="low",
        max_tokens=4096,
        prompt_caching=True,
        client=api.client(),
    )
    async with AgentSession[None](llm=claude) as session:
        await session.start(Receptionist(ops, instructions="You are the receptionist."))
        yield session


async def test_checks_availability_then_offers_times(
    session: AgentSession[None], api: StubMessagesAPI
) -> None:
    result: RunResult[None] = await session.run(user_input="Can I get a cleaning on Tuesday?")

    result.expect.next_event().is_function_call(
        name="check_availability", arguments=AVAILABILITY_ARGS
    )
    output = result.expect.next_event().is_function_call_output(is_error=False)
    assert "Morning: 09:00, 09:15" in output.event().item.output
    result.expect.next_event().is_message(role="assistant")
    result.expect.no_more_events()
    # The tool's text is what Claude read on the follow-up request.
    assert "Morning: 09:00, 09:15" in str(api.requests[-1]["messages"][-1])


async def test_unconfirmed_booking_is_refused_back_to_the_model(
    session: AgentSession[None], backend: FakeBackend
) -> None:
    result: RunResult[None] = await session.run(user_input="Book it for Alex Rivera, 416-555-0142.")

    result.expect.next_event().is_function_call(name="book_appointment")
    output = result.expect.next_event().is_function_call_output(is_error=True)
    assert "get a clear yes" in output.event().item.output
    assert backend.created == []


async def test_backend_outage_becomes_a_tool_error_with_next_steps(
    session: AgentSession[None], backend: FakeBackend
) -> None:
    backend.error = SchedulingUnavailableError("down")

    result: RunResult[None] = await session.run(user_input="Can I get a cleaning on Tuesday?")

    result.expect.next_event().is_function_call(name="check_availability")
    output = result.expect.next_event().is_function_call_output(is_error=True)
    assert output.event().item.output == UNAVAILABLE_MESSAGE
    result.expect.next_event().is_message(role="assistant")
