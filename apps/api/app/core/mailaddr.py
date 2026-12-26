"""A plain email address, safe to use as a To header (no display names, lists or quoting)."""

from typing import Final

_PART: Final = r'[^@\s,;:<>"()\[\]\\\x00-\x1f\x7f]+'
ADDRESS_PATTERN: Final = rf"^{_PART}@{_PART}$"
