from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models

from apps.business_units.models import BusinessUnit


class ShiftStatus(models.TextChoices):
    OPEN = "open", "Open"
    CLOSED = "closed", "Closed"


class PosDevice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.CASCADE, related_name="pos_devices"
    )
    device_code = models.CharField(
        max_length=8,
        unique=True,
        help_text="Unique short prefix (e.g. POS01) so offline receipt numbers never clash.",
    )
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["device_code"]

    def __str__(self) -> str:
        return f"{self.device_code} — {self.name}"

    def save(self, *args, **kwargs):
        self.device_code = self.device_code.strip().upper()
        return super().save(*args, **kwargs)


class PosShift(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="pos_shifts"
    )
    cashier = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="pos_shifts"
    )
    device = models.ForeignKey(
        PosDevice, null=True, blank=True, on_delete=models.SET_NULL, related_name="shifts"
    )
    status = models.CharField(
        max_length=16, choices=ShiftStatus.choices, default=ShiftStatus.OPEN, db_index=True
    )
    opening_cash_kobo = models.BigIntegerField(default=0)
    expected_cash_kobo = models.BigIntegerField(default=0)
    counted_cash_kobo = models.BigIntegerField(null=True, blank=True)
    difference_kobo = models.BigIntegerField(null=True, blank=True)
    opened_at = models.DateTimeField(auto_now_add=True, db_index=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closing_note = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-opened_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(opening_cash_kobo__gte=0),
                name="pos_shift_opening_cash_gte_0",
            )
        ]

    def __str__(self) -> str:
        return f"Shift {self.status} ({self.cashier.username})"


class PosHeldSale(models.Model):
    """Temporary parked cart during counter checkout; does NOT reserve stock."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.CASCADE, related_name="pos_held_sales"
    )
    shift = models.ForeignKey(
        PosShift, null=True, blank=True, on_delete=models.SET_NULL, related_name="held_sales"
    )
    cashier = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="pos_held_sales"
    )
    label = models.CharField(max_length=120, default="Held Sale")
    items_json = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.label} ({self.cashier.username})"
