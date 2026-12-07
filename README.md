# voice-agent

A real-time voice receptionist that books, finds, moves and cancels dental appointments in a
LiveKit voice session, with Claude driving the conversation and a separate scheduling API
holding the calendar. Phone calls would come in through LiveKit SIP, which is not set up here.

[![CI](https://github.com/ncodesbit/voice-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/ncodesbit/voice-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

The clinic, **Maple Street Dental, is fictional**, as are its clinicians, services and every
phone number in this repository (all 555 numbers).

## What it does

- Answers a call, finds out what the caller needs and checks real availability before
  offering times. It never makes times up.
- Books an appointment only after reading the details back and hearing a yes. The tool
  itself refuses to book without that confirmation.
- Looks up a caller's bookings by phone number or reference, and cancels or reschedules them
  (rescheduling is atomic: the old slot is kept if the new one is taken).
- Copes with failure: says "one moment" when a lookup is slow, and if the scheduling system
  is down it apologises and offers to take a message instead of guessing.
- Keeps speech natural: short turns, times said the way people say them, references spelled
  out one character at a time.

Two services:

- **`scheduling-api`**: FastAPI + SQLAlchemy (async) + SQLite. Services, clinicians, weekly
  hours, timezone-aware availability on a 15-minute grid, and bookings with database-enforced
  double-booking prevention and idempotent creation.
- **`receptionist-agent`**: a LiveKit Agents worker. Silero VAD, Deepgram speech-to-text,
  Claude (default `claude-opus-5-5`), Cartesia text-to-speech and LiveKit's turn detector.
  It reaches the calendar only through the API's HTTP interface.

## Architecture

```mermaid
flowchart LR
    caller(["Caller<br/>(browser or phone)"]) <-->|WebRTC / SIP| lk["LiveKit server"]
    lk <-->|audio| session

    subgraph agent ["receptionist-agent (worker)"]
        session["AgentSession<br/>VAD, STT, turn detector, TTS"] <--> claude["ClaudeLLM<br/>(LiveKit Anthropic plugin)"]
        claude <-->|function tools| receptionist["Receptionist<br/>(LiveKit adapter)"]
        receptionist --> tools["ReceptionistTools<br/>(no LiveKit imports)"]
        tools --> client["SchedulingClient<br/>timeouts, retries, error mapping"]
    end

    claude <-->|Messages API| anthropic["Anthropic API"]
    client -->|"HTTP/JSON, Idempotency-Key"| api["scheduling-api<br/>(FastAPI)"]
    api --> db[("SQLite")]
```

Each call is one LiveKit room and one `AgentSession`. Business logic sits in
`ReceptionistTools`, plain async methods that take a `SchedulingBackend` and return text for
the model; the `Receptionist` agent only adapts them to LiveKit function tools, adds filler
speech for slow calls and converts failures into `ToolError` messages the model can act on.

## Sample conversation

*Illustrative only: written to show the intended flow, not a recording or captured model
output. Tool calls are shown in brackets.*

> **Agent:** Hi, you've reached the virtual receptionist at Maple Street Dental. How can I help?
>
> **Caller:** Hi, could I get a cleaning tomorrow morning?
>
> *[check_availability(service="cleaning", date="2026-12-08")]*
>
> **Agent:** Tomorrow morning I have nine, nine fifteen or ten thirty. Which would suit you?
>
> **Caller:** Nine fifteen.
>
> **Agent:** Great. Can I take your full name and a phone number?
>
> **Caller:** Alex Rivera, 416 555 0142.
>
> **Agent:** So that's a cleaning on Tuesday, December eighth at nine fifteen, for Alex Rivera, number ending 0142. Shall I book it?
>
> **Caller:** Yes please.
>
> *[book_appointment(..., confirmed=true)]*
>
> **Agent:** You're booked. Your reference is K, 7, Q, 4, M, P. Anything else?
>
> **Caller:** No, that's all.
>
> *[end_call]*
>
> **Agent:** Thanks for calling, have a good day.

## Quick start

Requirements: [uv](https://docs.astral.sh/uv/) and, to talk to the agent, accounts with
LiveKit, Deepgram and Cartesia plus Anthropic API access. The tests need none of these.

```sh
make install                # uv sync --all-packages: both services and dev tools
make test                   # offline test suite, no keys needed

cp .env.example .env        # add LiveKit, Deepgram and Cartesia keys
ant auth login              # or set ANTHROPIC_API_KEY in .env
```

Then, in two terminals:

```sh
make api                    # scheduling API on http://127.0.0.1:8000 (docs at /docs)
make console                # talk to the agent with this machine's mic and speakers
```

Console mode runs the agent in the terminal, with no LiveKit server or room. It uses the
`console` command built into livekit-agents 1.9, which LiveKit has deprecated in favour of the
LiveKit CLI (`lk agent console`); either works with this worker.

**In a browser.** Point `LIVEKIT_URL`, `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` at a
LiveKit Cloud project, run `make api` and `make agent`, then open the
[Agents Playground](https://agents-playground.livekit.io) and connect to the same project.
The worker joins every new room automatically.

**With Docker.** `docker compose up --build` runs the API and the agent against the LiveKit
server in `.env`. For a fully local stack, add the dev-mode LiveKit server overlay, then mint
a token that a LiveKit client (such as the Playground's manual connection form) can use to
join a room on it:

```sh
docker compose -f docker-compose.yml -f docker-compose.livekit.yml up --build
LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret make token   # LiveKit's dev-mode defaults
```

The API seeds its demo calendar on first start. Explore it directly:

```sh
curl -s localhost:8000/v1/services
curl -s "localhost:8000/v1/availability?service_id=cleaning&date=2026-12-08"
```

## Configuration

Both services read environment variables, or `.env` in the working directory.
[`.env.example`](.env.example) lists every variable.

| Variable | Default | Used by | Purpose |
| --- | --- | --- | --- |
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | none | agent | LiveKit server and credentials |
| `ANTHROPIC_API_KEY` | none | agent | Optional if signed in with `ant auth login` |
| `DEEPGRAM_API_KEY`, `CARTESIA_API_KEY` | none | agent | Speech-to-text and text-to-speech |
| `LLM_MODEL` | `claude-opus-5-5` | agent | Any Claude model ID |
| `LLM_EFFORT` | `low` | agent | `output_config.effort`; `default` omits it |
| `LLM_MAX_TOKENS` | `4096` | agent | Per-response cap (thinking counts against it) |
| `LLM_PROMPT_CACHING` | `true` | agent | Cache the system prompt and tools across turns |
| `STT_MODEL`, `STT_LANGUAGE` | `nova-3`, `en-US` | agent | Deepgram model and language |
| `TTS_MODEL`, `TTS_VOICE` | `sonic-3`, plugin default | agent | Cartesia model and voice ID |
| `TURN_DETECTOR` | `v1-mini` | agent | `v1-mini` runs in-process; `v1` uses LiveKit Cloud Inference |
| `PREEMPTIVE_GENERATION` | `true` | agent | Start the reply before the turn is confirmed over |
| `NOISE_CANCELLATION` | `false` | agent | Krisp noise cancellation (LiveKit Cloud and the `noise-cancellation` extra) |
| `TOOL_FILLER_DELAY_SECONDS` | `1.5` | agent | Silence allowed before "one moment" |
| `SCHEDULING_API_URL` | `http://localhost:8000` | agent | Where the API lives |
| `SCHEDULING_API_TIMEOUT_SECONDS` | `2.5` | agent | Per-attempt HTTP timeout |
| `SCHEDULING_API_DEADLINE_SECONDS` | `6.0` | agent | Total time for one operation, retries included |
| `SCHEDULING_API_MAX_RETRIES` | `2` | agent | Retries for failures that are safe to repeat |
| `CLINIC_NAME`, `CLINIC_TIMEZONE` | `Maple Street Dental`, `America/Toronto` | both | The agent uses its copy only if the API is unreachable at call start |
| `DATABASE_URL` | `sqlite+aiosqlite:///./scheduling.db` | API | SQLAlchemy async URL |
| `SEED_DEMO_DATA` | `true` | API | Seed the fictional clinic into an empty database |
| `SLOT_MINUTES`, `BUFFER_MINUTES` | `15`, `10` | API | Booking grid and gap kept after each appointment |
| `MIN_NOTICE_MINUTES`, `BOOKING_HORIZON_DAYS` | `60`, `90` | API | How soon and how far ahead bookings are allowed |
| `API_HOST`, `API_PORT` | `127.0.0.1`, `8000` | API | Bind address |
| `LOG_LEVEL`, `LOG_FORMAT` | `INFO`, `json` | API | Logging (the agent's logging is set by the LiveKit CLI) |

## Tools the model can call

| Tool | Arguments | Behaviour |
| --- | --- | --- |
| `list_services` | none | Services and durations |
| `check_availability` | `service`, `date` (YYYY-MM-DD), `provider?` | Openings grouped by morning, afternoon and evening, plus how to build a start time |
| `book_appointment` | `service`, `start`, `patient_name`, `phone`, `confirmed`, `provider?`, `notes?` | Refuses unless `confirmed` is true; reuses one idempotency key per distinct request |
| `find_booking` | `phone?`, `reference?` | Upcoming bookings by phone, or one booking by reference |
| `cancel_booking` | `booking_id`, `confirmed` | Refuses unless confirmed; cancelling twice is harmless |
| `reschedule_booking` | `booking_id`, `new_start`, `confirmed` | Atomic move; on conflict the original booking is unchanged |
| `take_message` | `caller_name`, `phone`, `message` | Records a callback request; works when the API is down |
| `end_call` | none | LiveKit's built-in tool: lets the goodbye finish, then ends the call |

Service and clinician names are matched loosely ("teeth cleaning", "Dr Hale"). Failures come
back as one-line instructions for the model ("That time was just taken. Check availability
again and offer other times."), never as raw error codes.

## Scheduling API

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/v1/clinic` | Name, timezone, booking rules, weekly hours |
| `GET` | `/v1/services`, `/v1/providers` | Catalogue |
| `GET` | `/v1/availability?service_id&date&provider_id?` | Free start times for one clinic-local day |
| `POST` | `/v1/bookings` | Optional `Idempotency-Key` header; replays return `Idempotent-Replayed: true` |
| `GET` | `/v1/bookings/{id}`, `/v1/bookings?phone=` | Lookup |
| `POST` | `/v1/bookings/{id}/cancel` | Idempotent |
| `POST` | `/v1/bookings/{id}/reschedule` | Atomic |
| `GET` | `/healthz` | Liveness |

Errors share one envelope, and every response carries `X-Request-ID`:

```json
{"error": {"code": "slot_unavailable", "message": "That time was just taken. Please choose another time.", "request_id": "..."}}
```

OpenAPI docs are served at `/docs`.

## Design decisions and trade-offs

**The agent talks to an API, not the database.** Model-generated arguments are untrusted
input, so the rules that matter (opening hours, notice, no double booking) live behind an HTTP
boundary the agent cannot bypass. The same boundary is where a real practice-management
system would plug in, and it keeps the worker stateless.

**A uv workspace with two packages.** One lockfile and one set of dev tools, but separate
dependency closures: the API image carries no LiveKit or ONNX runtime and the agent image no
SQLAlchemy. Because `scheduling_api` is not installed in the agent's environment, the agent
cannot import it; its client models are written against the HTTP contract and ignore unknown
fields, so the two can deploy independently.

**Double booking is prevented by the database.** Each booking claims one row per 15-minute
cell it occupies (including the cleanup buffer) under a primary key of
`(provider_id, slot_start)`. Two concurrent writers cannot both commit; the loser's
`IntegrityError` becomes a clean `409 slot_unavailable`. A test fires twelve concurrent
bookings at one slot against a real SQLite file and expects exactly one success.

**Retries are safe because creation is idempotent.** The client retries connection failures
always, and timeouts and 5xx/429 only for operations that are safe to repeat. Booking
creation qualifies because it always sends an `Idempotency-Key`: the agent derives one key per
distinct booking request in a call, so a retried or repeated tool call replays the original
booking instead of creating a second. Reusing a key with a different body is a `422`.

**Confirmation is enforced in code, not only in the prompt.** `book_appointment`,
`cancel_booking` and `reschedule_booking` take a `confirmed` argument and refuse to act
without it, returning instructions to read the details back first. A model that skips the
confirmation step gets a refusal, not a booking.

**Latency levers, without claimed numbers.** Effort defaults to `low` (on Opus 5.5 thinking
always happens before the first token, and effort controls how much); `LLM_MODEL` can point
at a smaller model; preemptive generation starts the reply before the turn detector is sure
the caller has finished; the system prompt and tools are prompt-cached; every scheduling
call has a hard deadline. This repository contains no latency measurements.

**Claude-specific adjustments.** `ClaudeLLM` injects `output_config.effort`, guarantees a
request never ends on an assistant turn (the plugin only does this for 4.6 model IDs), and
drops sampling parameters that LiveKit's test judge adds. The details, and what was and was
not verified, are in [docs/claude-compatibility.md](docs/claude-compatibility.md).

**Time zones are explicit.** Availability is computed in the clinic's zone and stored in UTC.
On DST days, nonexistent local times are skipped, ambiguous ones resolve to the first
occurrence, and appointment length is measured in elapsed time.

## Testing

```sh
make check          # ruff, ruff format --check, mypy --strict, pytest
```

The default suite runs offline in about ten seconds:

- **Scheduling API** (64 tests): availability rules (closed days, end of day, buffers,
  overlaps, minimum notice, DST in both directions), booking validation, idempotency,
  concurrent double-booking against a SQLite file, atomic reschedule, cancellation and the
  OpenAPI contract.
- **Agent** (92 tests): `SchedulingClient` against `httpx.MockTransport` (retries, backoff,
  `Retry-After`, deadlines, error mapping, path encoding); `ReceptionistTools` against an
  in-memory fake; a real LiveKit `AgentSession` with Claude replaced by a scripted Messages API
  that streams thinking blocks and tool calls; request-shape tests for the Claude wrapper.
- **Live model** (4 tests, skipped by default): the real prompt, tools and model, graded with
  LiveKit's LLM judge. They call the Anthropic API, so they cost money:

  ```sh
  RUN_LLM_TESTS=1 uv run pytest -m llm
  ```

## What's verified

| Claim | How |
| --- | --- |
| API behaviour, booking rules, concurrency, idempotency | Automated tests |
| Agent tools, HTTP client, tool error handling | Automated tests with fakes |
| Requests sent to Claude: shape, effort, no prefill, no sampling parameters | Automated tests against a scripted Messages API, using the real plugin and SDK |
| Tool registration and the tool-call loop inside a LiveKit `AgentSession` | Automated tests (text only, scripted model) |
| Lint, formatting, strict typing | `ruff`, `mypy --strict` |
| The API starts and serves the seeded clinic | Run locally |
| The worker starts, registers its plugins and tries to connect to `LIVEKIT_URL` | Run locally against an absent server |
| Compose files are valid | `docker compose config` |

Not verified, because it needs provider keys or infrastructure this project was built
without:

- A live call: speech recognition, Claude's real responses, synthesized speech, turn-taking,
  console mode and the Agents Playground.
- The live-model tests above, and Claude accepting the exact request shape.
- Docker image builds and the compose stack running (the Dockerfiles' `uv sync` steps were
  exercised outside Docker).
- Telephony (SIP) and the noise-cancellation extra.

## Project layout

```text
packages/
  scheduling_api/                   FastAPI service (package: scheduling-api)
    src/scheduling_api/
      app.py, routes.py, schemas.py   HTTP layer, error envelope
      service.py, availability.py     booking rules and slot maths
      models.py, db.py, seed.py       SQLAlchemy models, engine, demo data
    Dockerfile
  agent/                            LiveKit worker (package: receptionist-agent)
    src/receptionist/
      worker.py                       entrypoint: one AgentSession per room
      agent.py                        LiveKit adapter (function tools, filler, ToolError)
      tools.py                        business logic, framework-free
      scheduling/                     typed HTTP client for the API
      llm.py                          Claude wrapper (effort, prefill, sampling)
      prompts.py, speech.py           instructions and speakable formatting
    Dockerfile
tests/
  scheduling_api/                   API tests
  agent/                            client, tools, session and Claude request tests
docs/claude-compatibility.md
scripts/dev_token.py                LiveKit token for local testing
docker-compose.yml                  API + agent
docker-compose.livekit.yml          optional local LiveKit dev server
```

## Limitations and roadmap

- **Caller identity is not verified.** Anyone who knows a phone number can hear and change
  its bookings. A real deployment needs verification (for example a code sent by SMS) before
  revealing or changing anything.
- **Messages go to the log.** `take_message` writes to a structured log as a stand-in; a real
  system would create a ticket or notify the front desk, and keep patient details out of logs.
- **The API has no authentication.** It is meant to sit on a private network next to the
  agent; exposing it would need service-to-service auth.
- **SQLite, single node.** Fine for a demo. PostgreSQL with an exclusion constraint on
  `tstzrange` would replace the slot-claim table for multi-instance deployments.
- **English only**, one clinic per deployment, no recording or consent flow, and no SIP trunk
  configuration.
- **Thinking is not replayed** between turns (a LiveKit `ChatContext` limitation; see the
  compatibility notes).
- Next: an evaluation set of scripted calls run against the live model, latency measurement
  per stage, and a real message hand-off.

## License

[MIT](LICENSE)
