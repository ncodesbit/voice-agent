"""The LiveKit-facing agent: function tools that delegate to `ReceptionistTools`."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from livekit.agents import Agent, RunContext, ToolError, function_tool
from livekit.agents.beta.tools import EndCallTool

from receptionist.tools import ReceptionistTools, ToolFailure

logger = logging.getLogger(__name__)

GREETING_INSTRUCTIONS = (
    "Greet the caller warmly in one sentence: say they've reached the clinic's virtual "
    "receptionist and ask how you can help."
)
FILLER = "One moment while I check that."
UNEXPECTED_FAILURE = (
    "Something went wrong on our side. Apologise, and offer to take a message so the front "
    "desk can call back."
)


class Receptionist(Agent):
    def __init__(
        self, tools: ReceptionistTools, *, instructions: str, filler_delay: float = 1.5
    ) -> None:
        super().__init__(
            instructions=instructions,
            tools=[
                # The framework's end-call tool lets the goodbye finish playing, then
                # closes the session and deletes the room so phone callers are hung up.
                EndCallTool(
                    end_instructions="Say a brief, warm goodbye.",
                    extra_description="Use it after the caller confirms they need nothing else.",
                    ignore_on_enter=True,  # not available while greeting
                )
            ],
        )
        self._ops = tools
        self._filler_delay = filler_delay

    async def on_enter(self) -> None:
        self.session.generate_reply(instructions=GREETING_INSTRUCTIONS)

    async def _run(self, context: RunContext[None], operation: Callable[[], Awaitable[str]]) -> str:
        """Run a tool, covering a slow backend with filler speech and translating
        failures into `ToolError`, whose message the model reads and relays."""
        try:
            async with context.with_filler(FILLER, delay=self._filler_delay):
                return await operation()
        except ToolFailure as exc:
            raise ToolError(exc.message) from exc
        except Exception as exc:
            logger.exception("tool crashed", extra={"tool": context.function_call.name})
            raise ToolError(UNEXPECTED_FAILURE) from exc

    @function_tool
    async def list_services(self, context: RunContext[None]) -> str:
        """List the services the clinic offers, with how long each takes."""
        return await self._run(context, self._ops.list_services)

    @function_tool
    async def check_availability(
        self, context: RunContext[None], service: str, date: str, provider: str | None = None
    ) -> str:
        """Look up free appointment times. Call this before offering any time.

        Args:
            service: The service, e.g. "cleaning", "check-up" or "whitening".
            date: The day to check, as YYYY-MM-DD in clinic time.
            provider: Optional clinician name, only if the caller asked for someone.
        """
        return await self._run(
            context, lambda: self._ops.check_availability(service, date, provider)
        )

    @function_tool
    async def book_appointment(
        self,
        context: RunContext[None],
        service: str,
        start: str,
        patient_name: str,
        phone: str,
        confirmed: bool,
        provider: str | None = None,
        notes: str | None = None,
    ) -> str:
        """Book an appointment at a time returned by check_availability.

        Args:
            service: The service to book.
            start: Start time in ISO 8601 with UTC offset, built as check_availability says.
            patient_name: The caller's full name, as they confirmed it.
            phone: The caller's phone number, including area code.
            confirmed: True only after reading the details back and hearing a clear yes.
            provider: Optional clinician, only if the caller asked for someone.
            notes: Optional short note for the clinic, e.g. "first visit".
        """
        return await self._run(
            context,
            lambda: self._ops.book_appointment(
                service=service,
                start=start,
                patient_name=patient_name,
                phone=phone,
                confirmed=confirmed,
                provider=provider,
                notes=notes,
            ),
        )

    @function_tool
    async def find_booking(
        self, context: RunContext[None], phone: str | None = None, reference: str | None = None
    ) -> str:
        """Find a caller's upcoming appointments by phone number, or one by its reference.

        Args:
            phone: The phone number the booking was made under.
            reference: The six-character booking reference, if the caller has it.
        """
        return await self._run(context, lambda: self._ops.find_booking(phone, reference))

    @function_tool
    async def cancel_booking(
        self, context: RunContext[None], booking_id: str, confirmed: bool
    ) -> str:
        """Cancel an appointment.

        Args:
            booking_id: The booking reference.
            confirmed: True only after reading the appointment back and hearing a clear yes.
        """
        return await self._run(context, lambda: self._ops.cancel_booking(booking_id, confirmed))

    @function_tool
    async def reschedule_booking(
        self, context: RunContext[None], booking_id: str, new_start: str, confirmed: bool
    ) -> str:
        """Move an appointment to a new time returned by check_availability.

        Args:
            booking_id: The booking reference.
            new_start: New start time in ISO 8601 with UTC offset.
            confirmed: True only after reading back the old and new times and hearing a yes.
        """
        return await self._run(
            context, lambda: self._ops.reschedule_booking(booking_id, new_start, confirmed)
        )

    @function_tool
    async def take_message(
        self, context: RunContext[None], caller_name: str, phone: str, message: str
    ) -> str:
        """Leave a message for the front desk to call the caller back.

        Args:
            caller_name: The caller's name.
            phone: A callback number, including area code.
            message: What the caller needs, in a sentence or two.
        """
        return await self._run(context, lambda: self._ops.take_message(caller_name, phone, message))
