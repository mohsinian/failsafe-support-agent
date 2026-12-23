"""Bangladeshi mobile numbers in one canonical form.

The orders export and incoming messages must be compared in the same form,
otherwise a customer's own order looks like someone else's.
"""

import re

# [0-9] rather than \d, so that Bangla digits are not silently accepted.
_MOBILE = re.compile(r"(?:\+880|880|0)(1[3-9][0-9]{8})")


def normalise_phone(raw: str) -> str | None:
    """Return +8801XXXXXXXXX, or None if this is not a Bangladeshi mobile number."""
    match = _MOBILE.fullmatch(re.sub(r"[\s-]", "", raw))
    return f"+880{match.group(1)}" if match else None
