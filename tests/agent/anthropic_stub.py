"""A scripted Messages API for offline tests of what the agent sends to Claude.

Responses are streamed as server-sent events in the shape the real API uses, including
the thinking blocks Claude Opus 5.5 emits before answering, so the tests exercise the
plugin's real request building and stream parsing.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2

Event = dict[str, Any]
Responder = Callable[[dict[str, Any]], list[Event]]


def _block(index: int, start: dict[str, Any], *deltas: dict[str, Any]) -> list[Event]:
    return [
        {"type": "content_block_start", "index": index, "content_block": start},
        *({"type": "content_block_delta", "index": index, "delta": d} for d in deltas),
        {"type": "content_block_stop", "index": index},
    ]


def thinking_block(index: int = 0, text: str = "The caller wants a cleaning.") -> list[Event]:
    return _block(
        index,
        {"type": "thinking", "thinking": "", "signature": ""},
        {"type": "thinking_delta", "thinking": text},
        {"type": "signature_delta", "signature": "c2lnbmF0dXJl"},
    )


def reply(text: str, *, thinking: bool = True) -> list[Event]:
    """An assistant turn that ends with text."""
    blocks = thinking_block() if thinking else []
    index = 1 if thinking else 0
    blocks += _block(index, {"type": "text", "text": ""}, {"type": "text_delta", "text": text})
    return _message(blocks, stop_reason="end_turn")


_tool_ids = itertools.count(1)


def tool_call(name: str, arguments: dict[str, Any], *, thinking: bool = True) -> list[Event]:
    """An assistant turn that calls one tool."""
    blocks = thinking_block() if thinking else []
    index = 1 if thinking else 0
    blocks += _block(
        index,
        {"type": "tool_use", "id": f"toolu_{next(_tool_ids):04d}", "name": name, "input": {}},
        {"type": "input_json_delta", "partial_json": json.dumps(arguments)},
    )
    return _message(blocks, stop_reason="tool_use")


def _message(blocks: list[Event], *, stop_reason: str) -> list[Event]:
    return [
        {
            "type": "message_start",
            "message": {
                "id": "msg_stub",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 120, "output_tokens": 1},
            },
        },
        *blocks,
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": 42},
        },
        {"type": "message_stop"},
    ]


class StubMessagesAPI:
    """Records every request body and answers it with the responder's events."""

    def __init__(self, responder: Responder) -> None:
        self.requests: list[dict[str, Any]] = []
        self._responder = responder

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        events = self._responder(body)
        stream = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        return httpx2.Response(
            200, content=stream.encode(), headers={"content-type": "text/event-stream"}
        )

    def client(self) -> anthropic.AsyncClient:
        return anthropic.AsyncClient(
            api_key="offline-test",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(self._handle)),
        )


def last_user_text(body: dict[str, Any]) -> str:
    """Text of the final user message, or '' when it carries tool results."""
    message = body["messages"][-1]
    content = message["content"]
    if isinstance(content, str):
        return content
    return " ".join(block.get("text", "") for block in content if block["type"] == "text")


def ends_with_tool_result(body: dict[str, Any]) -> bool:
    content = body["messages"][-1]["content"]
    return isinstance(content, list) and any(b["type"] == "tool_result" for b in content)
