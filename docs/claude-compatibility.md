# Claude compatibility notes

The agent talks to Claude through LiveKit's Anthropic plugin, wrapped by
[`receptionist.llm.ClaudeLLM`](../packages/agent/src/receptionist/llm.py). This page records
what that stack puts on the wire for the default model, `claude-opus-5-5`, where it needed
adjusting, and what is still unverified.

Versions examined (from `uv.lock`):

| Package | Version |
| --- | --- |
| `livekit-agents` | 1.9.1 |
| `livekit-plugins-anthropic` | 1.9.1 |
| `anthropic` (Python SDK) | 1.17.0, pinned `<2` |
| `httpx2` (SDK transport) | 2.18.0 |

**How this was checked.** By reading the plugin source and by tests that run the real plugin
and SDK against a scripted Messages API
([`tests/agent/test_claude_llm.py`](../tests/agent/test_claude_llm.py),
[`tests/agent/test_session.py`](../tests/agent/test_session.py)). Those tests pin the request
body and exercise the stream parser with Opus-style responses (thinking block, then text or
`tool_use`). No request was sent to the live API while building this project, so "accepted by
the API" below is a statement about documented behaviour, not an observed result.

## What a request contains

With the default settings, the first request of a call has exactly these top-level fields:

| Field | Value | Source |
| --- | --- | --- |
| `model` | `claude-opus-5-5` | `LLM_MODEL` |
| `max_tokens` | `4096` | `LLM_MAX_TOKENS`; the plugin's own default is 1024, which leaves little room once thinking counts against it |
| `stream` | `true` | plugin |
| `system` | one text block, with `cache_control: ephemeral` | the per-call instructions |
| `tools` | eight tools, `strict: true`, `additionalProperties: false`; last one carries `cache_control` | plugin (`_strict_tool_schema=True`); optional arguments become required-and-nullable |
| `messages` | conversation so far | LiveKit `ChatContext` |
| `output_config` | `{"effort": "low"}` | `LLM_EFFORT`, injected by `ClaudeLLM` |

Not sent: `thinking`, `temperature`, `top_p`, `top_k`, `tool_choice`, `metadata`. Opus 5.5
thinks without being asked, so omitting `thinking` is correct; sampling parameters and a
forced `tool_choice` would be rejected (see below).

## Findings

### 1. Effort is not exposed by the plugin: injected

The plugin has no effort option, but `LLM.chat()` forwards `extra_kwargs` to
`messages.create()`, and SDK 1.17 accepts `output_config`. `ClaudeLLM.chat()` adds
`output_config.effort` from `LLM_EFFORT` (default `low`), keeping any `output_config` a caller
passed explicitly. `LLM_EFFORT=default` omits it, so the model's own default applies.

Effort is the main latency lever on this model: thinking happens before the first text
token, and TTS cannot start until text arrives. `low` is a deliberate trade for a phone call,
where each turn is short and the tools carry the facts.

### 2. Thinking blocks in the stream: tolerated

The plugin's stream parser acts on `text_delta`, `input_json_delta` and `tool_use` block
boundaries and ignores everything else, so `thinking` blocks and their `thinking_delta` /
`signature_delta` events are dropped without error and never reach TTS. Usage from
`message_start` / `message_delta` is still recorded. Covered by
`test_thinking_blocks_are_tolerated_and_not_spoken` and
`test_tool_call_after_thinking_is_parsed`.

### 3. Thinking is never replayed

LiveKit's `ChatContext` has no item type for thinking, so thinking blocks are not stored and
the next request's assistant turn holds only `text` / `tool_use` blocks. After a tool call,
the follow-up request contains the `tool_use` and its `tool_result`, with no thinking
(`test_follow_up_replays_tool_use_without_thinking_blocks`).

- **Validity.** Omitting all earlier thinking blocks is allowed, and with none sent there is no
  thinking block for the preserved-thinking prefix check to reject.
- **Cost.** When Claude reads a tool result it no longer sees the reasoning that led to the
  call. Anthropic's guidance is to pass thinking back for the turn with the pending tool use.
  In this agent each tool call is self-describing (its arguments say what was asked) and
  turns are short, so the practical effect is expected to be small, but it is unmeasured.
  Fixing it properly means changes in LiveKit's `ChatContext`, not in this repo.

### 4. Assistant prefill: real incompatibility, worked around

Current Claude models reject a request whose final message is an assistant turn. Plugin
1.9.1 appends a user turn only for model IDs starting `claude-sonnet-4-6` or
`claude-opus-4-6`; for `claude-opus-5-5` it sends the history as-is. LiveKit can produce such
a history, for example when `generate_reply()` is called without instructions right after
the agent has spoken. (Calls with instructions are safe: LiveKit sends mid-conversation
instructions as a user-role message.)

`ensure_ends_with_user_turn()` appends a short `(continue)` user message in exactly that case
(and leaves tool calls, tool results and user turns alone). It returns a patched copy, so the
session's own history is unchanged. `test_upstream_plugin_still_sends_prefill_for_this_model`
pins the plugin behaviour: when an upgrade fixes it, that test fails and the workaround can go.

### 5. Sampling parameters: real incompatibility in LiveKit's test judge, worked around

Claude Opus 4.7 and later return 400 for requests carrying `temperature`, `top_p` or `top_k`.
The agent never sets them, but LiveKit's `ChatMessageAssert.judge()` passes
`temperature=0.0` for any non-GPT-5 model, and the plugin moves it into the request body.
`ClaudeLLM.chat()` drops all three, so the opt-in behaviour tests can use Claude as the judge.

### 6. Forced tool choice: handled by the plugin

Opus 5.5 does not support `tool_choice` of `any` or `tool`. The plugin already downgrades a
forced choice to `auto` for `claude-opus-5-5` (logging a warning once). The agent never
forces a tool. LiveKit's judge does (`tool_choice="required"`), so on this model it relies on
its system prompt to make Claude call `check_intent`. If Claude answered in prose instead, the
judge would fail the assertion rather than error.

### 7. Credentials

The plugin raises unless it gets an API key string, even when handed a ready client.
`ClaudeLLM` passes a zero-argument `anthropic.AsyncClient`, which resolves credentials itself
(`ANTHROPIC_API_KEY`, or the profile written by `ant auth login`), together with a placeholder
key string that the plugin only checks for presence.

### 8. Timeouts and retries

The plugin passes `timeout=conn_options.timeout` (LiveKit default 10 s) on every request,
which overrides client-level timeouts, and LiveKit retries failed requests per
`conn_options.max_retry` (default 3) only if no tokens have been streamed yet. The SDK client
is built with `max_retries=0` so the two layers do not multiply, matching the plugin's own
default client.

### 9. Prompt caching

`LLM_PROMPT_CACHING=true` sets the plugin's `caching="ephemeral"`, which marks the system
prompt, the last tool and the most recent assistant/user boundary. The system prompt is
rendered once per call and never edited, so the cached prefix stays valid for every turn.

## What is not verified

- That the live API accepts this exact request shape for `claude-opus-5-5`, including
  `strict: true` tools alongside `output_config.effort`.
- Real time-to-first-token at each effort level. No latency numbers are claimed anywhere in
  this repository.
- How the model behaves conversationally. `tests/agent/test_llm_behaviour.py` covers the key
  behaviours (checks availability before offering times, confirms before booking, offers a
  message during an outage, redirects emergencies) but only runs with `RUN_LLM_TESTS=1` and
  credentials.
