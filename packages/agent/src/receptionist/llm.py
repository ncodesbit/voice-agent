"""Claude via `livekit-plugins-anthropic`, with three adjustments for current models.

See docs/claude-compatibility.md for what the plugin sends and why these exist.

1. Effort. The plugin has no effort option, but `chat()` forwards `extra_kwargs` to
   `messages.create`, so `output_config={"effort": ...}` is injected here. On Claude
   Opus 5.5, thinking is always on and effort is the lever for time to first token.
2. No assistant prefill. Current Claude models reject a request whose last message is
   from the assistant. Plugin 1.9.1 appends a user turn only for 4.6 model IDs, so this
   wrapper guarantees one whenever the history would otherwise end on the assistant.
3. No sampling parameters. Claude Opus 4.7 and later reject `temperature`, `top_p` and
   `top_k`. The agent never sets them, but LiveKit's test judge passes `temperature=0`
   through `extra_kwargs`, so they are dropped here.
"""

from __future__ import annotations

import logging
from typing import Any

import anthropic
import httpx2
from livekit.agents import llm
from livekit.agents.types import (
    DEFAULT_API_CONNECT_OPTIONS,
    NOT_GIVEN,
    APIConnectOptions,
    NotGivenOr,
)
from livekit.agents.utils import is_given
from livekit.plugins import anthropic as lk_anthropic

from receptionist.config import Effort

logger = logging.getLogger(__name__)

CONTINUE_PROMPT = "(continue)"
SAMPLING_PARAMETERS = ("temperature", "top_p", "top_k")

# The plugin refuses to start without an API key string, even when handed a client.
# The client built below resolves credentials itself (ANTHROPIC_API_KEY, or the
# profile written by `ant auth login`), so this placeholder is never sent anywhere.
_CLIENT_MANAGED_KEY = "resolved-by-anthropic-client"


def build_anthropic_client() -> anthropic.AsyncClient:
    """Zero-argument SDK client, so both API keys and `ant auth login` profiles work.

    Retries are left to LiveKit (`conn_options`), matching the plugin's own default, and
    the read timeout allows for thinking before the first streamed token.
    """
    return anthropic.AsyncClient(
        max_retries=0,
        http_client=httpx2.AsyncClient(timeout=httpx2.Timeout(5.0, read=30.0)),
    )


class ClaudeLLM(lk_anthropic.LLM):
    def __init__(
        self,
        *,
        model: str,
        effort: Effort | None,
        max_tokens: int,
        prompt_caching: bool,
        client: anthropic.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            model=model,
            max_tokens=max_tokens,
            caching="ephemeral" if prompt_caching else NOT_GIVEN,
            client=client or build_anthropic_client(),
            api_key=_CLIENT_MANAGED_KEY,
        )
        self._effort = effort

    def chat(
        self,
        *,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool] | None = None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        parallel_tool_calls: NotGivenOr[bool] = NOT_GIVEN,
        tool_choice: NotGivenOr[llm.ToolChoice] = NOT_GIVEN,
        extra_kwargs: NotGivenOr[dict[str, Any]] = NOT_GIVEN,
    ) -> lk_anthropic.LLMStream:
        extra = dict(extra_kwargs) if is_given(extra_kwargs) else {}
        for name in SAMPLING_PARAMETERS:
            if extra.pop(name, None) is not None:
                logger.debug("dropped sampling parameter %s", name)
        if self._effort is not None:
            extra["output_config"] = {"effort": self._effort, **extra.get("output_config", {})}
        return super().chat(
            chat_ctx=ensure_ends_with_user_turn(chat_ctx),
            tools=tools,
            conn_options=conn_options,
            parallel_tool_calls=parallel_tool_calls,
            tool_choice=tool_choice,
            extra_kwargs=extra,
        )


def ensure_ends_with_user_turn(chat_ctx: llm.ChatContext) -> llm.ChatContext:
    """Return a context whose last conversational item is not an assistant message.

    Tool calls and results are fine (results go out as user-role tool_result blocks), as
    are trailing system messages (the plugin sends mid-conversation ones as user-role
    instructions). Only a plain assistant message would be read as prefill.
    """
    for item in reversed(chat_ctx.items):
        if item.type in ("function_call", "function_call_output"):
            return chat_ctx
        if item.type == "message":
            if item.role != "assistant":
                return chat_ctx
            patched = chat_ctx.copy()
            patched.add_message(role="user", content=CONTINUE_PROMPT)
            return patched
    return chat_ctx
