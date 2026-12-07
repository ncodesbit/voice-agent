from __future__ import annotations

from livekit.agents import llm
from livekit.agents.metrics.usage import AgentSessionUsage, LLMModelUsage, TTSModelUsage

from receptionist.observability import summarize_usage, turn_latency_fields


def test_turn_latency_keeps_only_the_headline_metrics() -> None:
    message = llm.ChatMessage(
        role="assistant",
        content=["Sure."],
        metrics={"llm_node_ttft": 0.41234, "e2e_latency": 1.2, "started_speaking_at": 99.0},
    )

    assert turn_latency_fields(message) == {"llm_node_ttft": 0.412, "e2e_latency": 1.2}


def test_turn_latency_is_empty_for_messages_without_metrics() -> None:
    assert turn_latency_fields(llm.ChatMessage(role="assistant", content=["Hi."])) == {}


def test_usage_summary_drops_zero_counters() -> None:
    usage = AgentSessionUsage(
        model_usage=[
            LLMModelUsage(
                provider="api.anthropic.com",
                model="claude-opus-5-5",
                input_tokens=1200,
                input_cached_tokens=900,
                output_tokens=80,
            ),
            TTSModelUsage(provider="cartesia", model="sonic-3", characters_count=240),
        ]
    )

    assert summarize_usage(usage) == [
        {
            "type": "llm_usage",
            "provider": "api.anthropic.com",
            "model": "claude-opus-5-5",
            "input_tokens": 1200,
            "input_cached_tokens": 900,
            "output_tokens": 80,
        },
        {"type": "tts_usage", "provider": "cartesia", "model": "sonic-3", "characters_count": 240},
    ]
