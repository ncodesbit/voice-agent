"""Worker entrypoint: one AgentSession per LiveKit room (one phone or web call).

Run locally with `python -m receptionist.worker console|dev|start`, or point the
LiveKit CLI / `python -m livekit.agents start` at this file: it exposes `server`.
"""

from __future__ import annotations

import datetime as dt
import logging
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import (
    AgentServer,
    AgentSession,
    JobContext,
    JobProcess,
    cli,
    inference,
    room_io,
)
from livekit.agents.voice.room_io.types import NoiseCancellationParams
from livekit.plugins import cartesia, deepgram, silero

from receptionist.agent import Receptionist
from receptionist.config import AgentSettings
from receptionist.llm import ClaudeLLM
from receptionist.messages import LogMessageSink
from receptionist.observability import attach_session_logging
from receptionist.prompts import ClinicContext, build_instructions
from receptionist.scheduling import RetryPolicy, SchedulingClient, SchedulingError
from receptionist.speech import describe_opening_hours
from receptionist.tools import ReceptionistTools

logger = logging.getLogger(__name__)

# Provider SDKs read their keys from the process environment, so a local `.env` is
# exported here. Variables that are already set (e.g. by Docker) take precedence.
load_dotenv()


def prewarm(proc: JobProcess) -> None:
    """Load the VAD model once per worker process rather than once per call."""
    proc.userdata["vad"] = silero.VAD.load()


server = AgentServer(setup_fnc=prewarm)


@server.rtc_session()
async def entrypoint(ctx: JobContext) -> None:
    settings = AgentSettings()
    ctx.log_context_fields = {"room": ctx.room.name}

    client = SchedulingClient(
        settings.scheduling_api_url,
        timeout=settings.scheduling_api_timeout_seconds,
        deadline=settings.scheduling_api_deadline_seconds,
        retry=RetryPolicy(max_retries=settings.scheduling_api_max_retries),
    )
    ctx.add_shutdown_callback(client.aclose)

    clinic = await load_clinic_context(client, settings)
    tools = ReceptionistTools(client, tz=clinic.tz, message_sink=LogMessageSink())
    agent = Receptionist(
        tools,
        instructions=build_instructions(clinic, dt.datetime.now(dt.UTC)),
        filler_delay=settings.tool_filler_delay_seconds,
    )

    session: AgentSession[None] = AgentSession(
        vad=ctx.proc.userdata["vad"],
        stt=deepgram.STT(model=settings.stt_model, language=settings.stt_language),
        llm=ClaudeLLM(
            model=settings.llm_model,
            effort=settings.llm_effort,
            max_tokens=settings.llm_max_tokens,
            prompt_caching=settings.llm_prompt_caching,
        ),
        tts=_build_tts(settings),
        turn_handling={
            # Audio end-of-turn model: waits out mid-sentence pauses ("my number is...
            # four one six...") that a silence timeout would treat as the end of a turn.
            "turn_detection": inference.TurnDetector(version=settings.turn_detector),
            "preemptive_generation": {"enabled": settings.preemptive_generation},
        },
    )
    attach_session_logging(session, ctx)

    await session.start(agent=agent, room=ctx.room, room_options=_room_options(settings))


async def load_clinic_context(client: SchedulingClient, settings: AgentSettings) -> ClinicContext:
    """Clinic name, timezone and hours from the API (the source of truth), falling back to
    configuration so the agent can still answer and take messages if the API is down."""
    try:
        clinic = await client.get_clinic()
    except SchedulingError:
        logger.warning("scheduling api unreachable at call start; using configured clinic")
        return ClinicContext(
            name=settings.clinic_name, tz=ZoneInfo(settings.clinic_timezone), opening_hours=None
        )
    return ClinicContext(
        name=clinic.name,
        tz=ZoneInfo(clinic.timezone),
        opening_hours=describe_opening_hours(clinic.opening_hours),
    )


def _build_tts(settings: AgentSettings) -> cartesia.TTS:
    if settings.tts_voice:
        return cartesia.TTS(model=settings.tts_model, voice=settings.tts_voice)
    return cartesia.TTS(model=settings.tts_model)  # the plugin's default voice


def _room_options(settings: AgentSettings) -> room_io.RoomOptions:
    if not settings.noise_cancellation:
        return room_io.RoomOptions()
    # Imported lazily: the plugin is an optional extra and only works on LiveKit Cloud.
    import livekit.plugins.noise_cancellation as noise_cancellation

    def _select(params: NoiseCancellationParams) -> rtc.NoiseCancellationOptions:
        options: rtc.NoiseCancellationOptions = (
            noise_cancellation.BVCTelephony()  # tuned for narrowband phone audio
            if params.participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP
            else noise_cancellation.BVC()
        )
        return options

    return room_io.RoomOptions(audio_input=room_io.AudioInputOptions(noise_cancellation=_select))


if __name__ == "__main__":
    cli.run_app(server)
