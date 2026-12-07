"""What the agent sends to Claude, checked against a scripted Messages API.

These pin the behaviour documented in docs/claude-compatibility.md. They prove what this
code puts on the wire; whether the live API accepts it needs a real key (see the `llm`
marked tests).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from livekit.agents import llm
from livekit.plugins import anthropic as lk_anthropic

from receptionist.agent import Receptionist
from receptionist.llm import CONTINUE_PROMPT, ClaudeLLM, ensure_ends_with_user_turn
from receptionist.tools import ReceptionistTools
from tests.agent.anthropic_stub import StubMessagesAPI, reply, tool_call
from tests.agent.fakes import TORONTO, FakeBackend, RecordingSink

MODEL = "claude-opus-5-5"


def receptionist_tools() -> list[llm.Tool]:
    ops = ReceptionistTools(FakeBackend(), tz=TORONTO, message_sink=RecordingSink())
    return llm.ToolContext(Receptionist(ops, instructions="Be helpful.").tools).flatten()


def claude(api: StubMessagesAPI, **overrides: Any) -> ClaudeLLM:
    options: dict[str, Any] = {
        "model": MODEL,
        "effort": "low",
        "max_tokens": 4096,
        "prompt_caching": True,
    }
    options.update(overrides)
    return ClaudeLLM(client=api.client(), **options)


def conversation() -> llm.ChatContext:
    ctx = llm.ChatContext()
    ctx.add_message(role="system", content="You are the receptionist.")
    ctx.add_message(role="user", content="Can I book a cleaning on Tuesday?")
    return ctx


async def collect(stream: lk_anthropic.LLMStream) -> list[llm.ChatChunk]:
    async with stream:
        return [chunk async for chunk in stream]


async def test_request_shape_for_opus_5_5() -> None:
    api = StubMessagesAPI(lambda _: reply("Sure."))

    await collect(claude(api).chat(chat_ctx=conversation(), tools=receptionist_tools()))

    body = api.requests[0]
    assert body["model"] == MODEL
    assert body["max_tokens"] == 4096
    assert body["output_config"] == {"effort": "low"}
    assert body["stream"] is True
    # Opus 5.5 always thinks and rejects sampling parameters and forced tool choice;
    # none of them are sent.
    for absent in ("thinking", "temperature", "top_p", "top_k", "tool_choice"):
        assert absent not in body
    assert body["system"] == [
        {
            "type": "text",
            "text": "You are the receptionist.",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}


async def test_tool_definitions_match_the_receptionist() -> None:
    api = StubMessagesAPI(lambda _: reply("Sure."))

    await collect(claude(api).chat(chat_ctx=conversation(), tools=receptionist_tools()))

    tools = {tool["name"]: tool for tool in api.requests[0]["tools"]}
    assert set(tools) == {
        "list_services",
        "check_availability",
        "book_appointment",
        "find_booking",
        "cancel_booking",
        "reschedule_booking",
        "take_message",
        "end_call",
    }
    booking = tools["book_appointment"]["input_schema"]
    assert set(booking["required"]) >= {"service", "start", "patient_name", "phone", "confirmed"}
    assert booking["properties"]["confirmed"]["type"] == "boolean"
    assert "context" not in booking["properties"]  # LiveKit's RunContext is not exposed


async def test_effort_can_be_left_to_the_model_default() -> None:
    api = StubMessagesAPI(lambda _: reply("Sure."))

    await collect(claude(api, effort=None).chat(chat_ctx=conversation()))

    assert "output_config" not in api.requests[0]


async def test_explicit_output_config_from_callers_is_kept() -> None:
    api = StubMessagesAPI(lambda _: reply("Sure."))

    stream = claude(api).chat(
        chat_ctx=conversation(), extra_kwargs={"output_config": {"effort": "high"}}
    )
    await collect(stream)

    assert api.requests[0]["output_config"] == {"effort": "high"}


async def test_sampling_parameters_from_livekit_helpers_are_dropped() -> None:
    """LiveKit's `judge()` passes temperature=0, which Opus 4.7 and later reject."""
    api = StubMessagesAPI(lambda _: reply("Sure."))

    stream = claude(api).chat(chat_ctx=conversation(), extra_kwargs={"temperature": 0.0})
    await collect(stream)

    assert "temperature" not in api.requests[0]


async def test_thinking_blocks_are_tolerated_and_not_spoken() -> None:
    api = StubMessagesAPI(lambda _: reply("I can help with that."))

    chunks = await collect(claude(api).chat(chat_ctx=conversation()))

    spoken = "".join(c.delta.content or "" for c in chunks if c.delta)
    assert spoken == "I can help with that."
    usage = [c.usage for c in chunks if c.usage]
    assert usage[-1] is not None
    assert usage[-1].completion_tokens == 42


async def test_tool_call_after_thinking_is_parsed() -> None:
    arguments = {"service": "cleaning", "date": "2026-12-08"}
    api = StubMessagesAPI(lambda _: tool_call("check_availability", arguments))

    chunks = await collect(claude(api).chat(chat_ctx=conversation(), tools=receptionist_tools()))

    calls = [call for c in chunks if c.delta for call in c.delta.tool_calls]
    assert [(call.name, json.loads(call.arguments)) for call in calls] == [
        ("check_availability", arguments)
    ]


async def test_follow_up_replays_tool_use_without_thinking_blocks() -> None:
    ctx = conversation()
    ctx.items.append(
        llm.FunctionCall(
            call_id="toolu_0001",
            name="check_availability",
            arguments='{"service": "cleaning", "date": "2026-12-08"}',
        )
    )
    ctx.items.append(
        llm.FunctionCallOutput(
            call_id="toolu_0001",
            name="check_availability",
            output="Morning: 09:00, 09:15",
            is_error=False,
        )
    )
    api = StubMessagesAPI(lambda _: reply("Nine or nine fifteen?"))

    await collect(claude(api).chat(chat_ctx=ctx, tools=receptionist_tools()))

    assistant, result = api.requests[0]["messages"][-2:]
    assert assistant["role"] == "assistant"
    assert [block["type"] for block in assistant["content"]] == ["tool_use"]
    assert result["role"] == "user"
    assert [block["type"] for block in result["content"]] == ["tool_result"]
    assert "thinking" not in json.dumps(api.requests[0]["messages"])


async def test_never_ends_a_request_on_an_assistant_turn() -> None:
    ctx = conversation()
    ctx.add_message(role="assistant", content="Which day works for you?")
    api = StubMessagesAPI(lambda _: reply("Tuesday at nine?"))

    await collect(claude(api).chat(chat_ctx=ctx))

    last = api.requests[0]["messages"][-1]
    assert last["role"] == "user"
    assert CONTINUE_PROMPT in json.dumps(last)


async def test_upstream_plugin_still_sends_prefill_for_this_model() -> None:
    """Pins the plugin behaviour `ensure_ends_with_user_turn` exists for. If this starts
    failing after an upgrade, the plugin has fixed it and the workaround can go."""
    ctx = conversation()
    ctx.add_message(role="assistant", content="Which day works for you?")
    api = StubMessagesAPI(lambda _: reply("Tuesday at nine?"))
    plain = lk_anthropic.LLM(model=MODEL, client=api.client(), api_key="offline-test")

    await collect(plain.chat(chat_ctx=ctx))

    assert api.requests[0]["messages"][-1]["role"] == "assistant"


@pytest.mark.parametrize(
    ("last", "patched"),
    [
        (llm.ChatMessage(role="user", content=["Hi"]), False),
        (llm.ChatMessage(role="assistant", content=["Hello!"]), True),
        (llm.FunctionCall(call_id="c1", name="list_services", arguments="{}"), False),
        (
            llm.FunctionCallOutput(call_id="c1", name="list_services", output="x", is_error=False),
            False,
        ),
    ],
)
def test_ensure_ends_with_user_turn_only_patches_trailing_assistant_text(
    last: llm.ChatItem, patched: bool
) -> None:
    ctx = conversation()
    ctx.items.append(last)

    result = ensure_ends_with_user_turn(ctx)

    assert (result is not ctx) is patched
    assert ctx.items[-1] is last  # the session's own history is never modified
