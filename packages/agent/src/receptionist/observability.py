"""Per-turn latency and end-of-call usage logging for an AgentSession.

LiveKit's log setup renders `extra={...}` fields (JSON in production, coloured in dev),
so everything here is plain stdlib logging with structured fields.
"""

from __future__ import annotations

import logging
from typing import Any

from livekit.agents import (
    AgentSession,
    CloseEvent,
    ConversationItemAddedEvent,
    ErrorEvent,
    JobContext,
    llm,
)
from livekit.agents.metrics.usage import AgentSessionUsage

logger = logging.getLogger(__name__)

TURN_METRICS = ("llm_node_ttft", "tts_node_ttfb", "e2e_latency")


def turn_latency_fields(item: llm.ChatMessage) -> dict[str, float]:
    """Latency figures LiveKit attaches to an assistant message, rounded to milliseconds."""
    metrics: dict[str, Any] = dict(item.metrics)
    return {key: round(float(metrics[key]), 3) for key in TURN_METRICS if key in metrics}


def summarize_usage(usage: AgentSessionUsage) -> list[dict[str, Any]]:
    """One compact dict per model/provider, keeping only non-zero counters."""
    summary: list[dict[str, Any]] = []
    for model_usage in usage.model_usage:
        fields = model_usage.model_dump()
        compact = {
            key: value
            for key, value in fields.items()
            if key in ("type", "provider", "model") or (isinstance(value, int | float) and value)
        }
        summary.append(compact)
    return summary


def attach_session_logging(session: AgentSession[Any], ctx: JobContext) -> None:
    @session.on("conversation_item_added")
    def _on_item(event: ConversationItemAddedEvent) -> None:
        item = event.item
        if isinstance(item, llm.ChatMessage) and item.role == "assistant":
            latency = turn_latency_fields(item)
            if latency:
                logger.info("agent turn", extra=latency)

    @session.on("error")
    def _on_error(event: ErrorEvent) -> None:
        logger.warning(
            "session error",
            extra={"error": repr(event.error), "source": type(event.source).__name__},
        )

    @session.on("close")
    def _on_close(event: CloseEvent) -> None:
        logger.info("session closed", extra={"reason": event.reason.value})

    async def _log_usage() -> None:
        logger.info("session usage", extra={"usage": summarize_usage(session.usage)})

    ctx.add_shutdown_callback(_log_usage)
