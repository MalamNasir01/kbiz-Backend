from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError

_NG_LOCAL_RE = re.compile(r"^0([789][01]\d{8})$")
_NG_NO_ZERO_RE = re.compile(r"^([789][01]\d{8})$")
_NG_INTL_RE = re.compile(r"^\+?2340?([789][01]\d{8})$")


def normalize_nigerian_phone(raw: str) -> str:
    """Normalize common Nigerian mobile phone formats to E.164 (+234XXXXXXXXXX)."""
    if not raw or not raw.strip():
        return ""
    cleaned = re.sub(r"[\s\-()]+", "", raw.strip())
    for pattern in (_NG_LOCAL_RE, _NG_NO_ZERO_RE, _NG_INTL_RE):
        match = pattern.match(cleaned)
        if match:
            return f"+234{match.group(1)}"
    raise ValidationError(
        "Enter a valid Nigerian phone number (e.g. 0803 123 4567 or +234 803 123 4567)."
    )


def round_kobo(value: Decimal) -> int:
    """Round a Decimal kobo figure to the nearest integer kobo using ROUND_HALF_UP."""
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def multiply_kobo(unit_kobo: int, qty: Decimal) -> int:
    """Multiply integer kobo by a Decimal quantity and round to integer kobo."""
    return round_kobo(Decimal(unit_kobo) * qty)


def apply_bps(amount_kobo: int, bps: int) -> int:
    """Apply basis points (e.g. 750 bps = 7.50%) to integer kobo."""
    return round_kobo(Decimal(amount_kobo) * Decimal(bps) / Decimal("10000"))
