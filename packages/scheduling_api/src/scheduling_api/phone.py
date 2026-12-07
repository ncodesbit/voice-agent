from __future__ import annotations

import re

_NON_DIGITS = re.compile(r"\D")


def normalize_phone(raw: str) -> str:
    """Normalise a phone number to E.164.

    Ten-digit numbers are treated as North American (NANP) numbers, which matches
    the clinic's market. Numbers written with a leading ``+`` are kept as
    international numbers. Anything else is rejected rather than guessed at.
    """
    text = raw.strip()
    digits = _NON_DIGITS.sub("", text)
    if text.startswith("+"):
        if 8 <= len(digits) <= 15:
            return f"+{digits}"
    elif len(digits) == 10:
        return f"+1{digits}"
    elif len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    raise ValueError("phone number must be a 10-digit North American number or start with +")
