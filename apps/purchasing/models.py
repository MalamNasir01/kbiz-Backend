from __future__ import annotations

import secrets
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.business_units.models import BusinessUnit
from apps.catalog.models import ProductVariant
from apps.core.utils import multiply_kobo, normalize_nigerian_phone


class PurchaseStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    RECEIVED = "received", "Received"
    CANCELLED = "cancelled", "Cancelled"


class Supplier(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="suppliers",
    )
    name = models.CharField(max_length=160)
    phone_e164 = models.CharField(max_length=20, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    address = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        if self.phone_e164:
            self.phone_e164 = normalize_nigerian_phone(self.phone_e164)
        return super().save(*args, **kwargs)


class Purchase(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="purchases"
    )
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="purchases")
    reference_number = models.CharField(max_length=40, unique=True, blank=True)
    status = models.CharField(
        max_length=16, choices=PurchaseStatus.choices, default=PurchaseStatus.DRAFT, db_index=True
    )
    total_cost_kobo = models.BigIntegerField(default=0)
    notes = models.TextField(blank=True, default="")
    received_at = models.DateTimeField(null=True, blank=True)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="received_purchases",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_purchases",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.reference_number} ({self.status})"

    def save(self, *args, **kwargs):
        if not self.reference_number:
            stamp = timezone.localdate().strftime("%Y%m%d")
            self.reference_number = f"PO-{stamp}-{secrets.token_hex(3).upper()}"
        return super().save(*args, **kwargs)


class PurchaseLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    purchase = models.ForeignKey(Purchase, on_delete=models.CASCADE, related_name="lines")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="purchase_lines")
    qty = models.DecimalField(max_digits=14, decimal_places=3)
    unit_cost_kobo = models.BigIntegerField()
    line_cost_kobo = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(qty__gt=Decimal("0")),
                name="purchase_line_qty_gt_0",
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost_kobo__gte=0),
                name="purchase_line_unit_cost_gte_0",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.qty} x {self.variant.sku} @ {self.unit_cost_kobo}"

    def save(self, *args, **kwargs):
        self.line_cost_kobo = multiply_kobo(self.unit_cost_kobo, self.qty)
        return super().save(*args, **kwargs)
