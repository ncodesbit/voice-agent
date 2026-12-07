"""Where caller messages go when the agent cannot complete a request itself."""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Protocol

logger = logging.getLogger("receptionist.messages")


@dataclass(frozen=True, slots=True)
class CallerMessage:
    caller_name: str
    phone: str
    message: str
    received_at: dt.datetime


class MessageSink(Protocol):
    async def record(self, message: CallerMessage) -> None: ...


class LogMessageSink:
    """Writes messages to the structured log.

    A stand-in for a real hand-off (ticketing system, email, SMS to the front desk).
    It keeps the fallback path working end to end when the scheduling API is down, but
    log storage is not an appropriate long-term home for patient contact details.
    """

    async def record(self, message: CallerMessage) -> None:
        logger.warning(
            "caller message for the front desk",
            extra={
                "caller_name": message.caller_name,
                "phone": message.phone,
                "caller_message": message.message,
                "received_at": message.received_at.isoformat(),
            },
        )
