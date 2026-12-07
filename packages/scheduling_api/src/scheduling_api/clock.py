from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

# Returns the current time as an aware UTC datetime. Injected so tests can pin "now".
type Clock = Callable[[], datetime]


def system_clock() -> datetime:
    return datetime.now(UTC)
