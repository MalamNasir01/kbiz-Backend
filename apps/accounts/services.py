from __future__ import annotations

import base64
import hashlib
import io
import secrets
from datetime import timedelta

import pyotp
import qrcode
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import LoginAttempt, User


def _hash_identifier(prefix: str, value: str) -> str:
    digest = hashlib.sha256(value.strip().lower().encode("utf-8")).hexdigest()[:48]
    return f"{prefix}:{digest}"


def is_login_locked(username: str, ip_address: str) -> tuple[bool, int]:
    now = timezone.now()
    keys = [_hash_identifier("username", username)]
    if ip_address:
        keys.append(_hash_identifier("ip", ip_address))
    locked = (
        LoginAttempt.objects.filter(identifier__in=keys, locked_until__gt=now)
        .order_by("-locked_until")
        .first()
    )
    if locked and locked.locked_until:
        remaining = int((locked.locked_until - now).total_seconds())
        return True, max(remaining, 1)
    return False, 0


def record_failed_login(username: str, ip_address: str) -> None:
    now = timezone.now()
    max_attempts = getattr(settings, "LOGIN_MAX_FAILED_ATTEMPTS", 5)
    lock_minutes = getattr(settings, "LOGIN_LOCKOUT_MINUTES", 15)
    keys = [_hash_identifier("username", username)]
    if ip_address:
        keys.append(_hash_identifier("ip", ip_address))
    with transaction.atomic():
        for key in keys:
            attempt, _ = LoginAttempt.objects.select_for_update().get_or_create(identifier=key)
            if attempt.locked_until and attempt.locked_until <= now:
                attempt.failed_count = 0
                attempt.locked_until = None
            attempt.failed_count += 1
            if attempt.failed_count >= max_attempts:
                attempt.locked_until = now + timedelta(minutes=lock_minutes)
            attempt.save(update_fields=["failed_count", "locked_until", "updated_at"])


def clear_failed_logins(username: str, ip_address: str) -> None:
    keys = [_hash_identifier("username", username)]
    if ip_address:
        keys.append(_hash_identifier("ip", ip_address))
    LoginAttempt.objects.filter(identifier__in=keys).delete()


def generate_totp_setup(user: User) -> tuple[str, str, str]:
    secret = pyotp.random_base32()
    user.pending_totp_secret = secret
    user.save(update_fields=["pending_totp_secret", "updated_at"])
    totp = pyotp.TOTP(secret)
    uri = totp.provisioning_uri(name=user.username, issuer_name="Kwargana Biz Enterprise")
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf)
    qr_data_uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    return secret, uri, qr_data_uri


def verify_totp_code(secret: str, code: str) -> bool:
    if not secret or not code:
        return False
    totp = pyotp.TOTP(secret)
    return bool(totp.verify(code.strip(), valid_window=1))


def generate_recovery_codes(count: int = 8) -> tuple[list[str], list[str]]:
    plaintext_codes: list[str] = []
    hashed_codes: list[str] = []
    for _ in range(count):
        raw = f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        plaintext_codes.append(raw)
        hashed_codes.append(make_password(raw))
    return plaintext_codes, hashed_codes


def consume_recovery_code(user: User, code: str) -> bool:
    normalized = code.strip().upper()
    remaining = list(user.recovery_code_hashes or [])
    for idx, hashed in enumerate(remaining):
        if check_password(normalized, hashed):
            remaining.pop(idx)
            user.recovery_code_hashes = remaining
            user.save(update_fields=["recovery_code_hashes", "updated_at"])
            return True
    return False
