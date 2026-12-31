from __future__ import annotations

import datetime
import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.text import slugify

from apps.core.utils import normalize_nigerian_phone


class BusinessUnit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120, unique=True)
    slug = models.SlugField(max_length=140, unique=True, blank=True)
    description = models.TextField(blank=True, default="")
    sells_online = models.BooleanField(default=True)
    enable_poultry = models.BooleanField(default=False)
    enable_crops = models.BooleanField(default=False)
    receipt_prefix = models.CharField(max_length=6, unique=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        self.receipt_prefix = self.receipt_prefix.strip().upper()
        return super().save(*args, **kwargs)

    def clean(self) -> None:
        self.receipt_prefix = self.receipt_prefix.strip().upper()
        if not self.receipt_prefix.isalnum():
            raise ValidationError({"receipt_prefix": "Receipt prefix must be alphanumeric."})


class UnitOfMeasure(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="uoms",
        help_text="Null means shared across all business units.",
    )
    name = models.CharField(max_length=64)
    code = models.CharField(max_length=24)
    allow_decimal = models.BooleanField(default=False)
    base_uom = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="derived_uoms",
    )
    conversion_factor = models.DecimalField(
        max_digits=14,
        decimal_places=6,
        default=Decimal("1.000000"),
        help_text="How many base_uom units equal 1 of this unit (e.g. 1 crate = 30 eggs).",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(conversion_factor__gt=Decimal("0")),
                name="uom_conversion_factor_gt_zero",
            ),
            models.UniqueConstraint(
                fields=["business_unit", "code"],
                name="unique_uom_code_per_unit",
            ),
            models.UniqueConstraint(
                fields=["code"],
                condition=models.Q(business_unit__isnull=True),
                name="unique_global_uom_code",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.code})"

    def clean(self) -> None:
        if self.base_uom_id and self.base_uom_id == self.id:
            raise ValidationError({"base_uom": "A unit cannot reference itself as base_uom."})
        if self.conversion_factor <= 0:
            raise ValidationError({"conversion_factor": "Conversion factor must be greater than zero."})


class SystemSetting(models.Model):
    """Singleton global settings table (always id=1)."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    business_name = models.CharField(max_length=160, default="Kwargana Biz Enterprise")
    whatsapp_number_e164 = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text="Placeholder until configured by the owner.",
    )
    contact_phone = models.CharField(max_length=32, blank=True, default="[PLACEHOLDER: SHOP PHONE]")
    contact_email = models.CharField(max_length=160, blank=True, default="[PLACEHOLDER: CONTACT EMAIL]")
    physical_address = models.TextField(blank=True, default="[PLACEHOLDER: SHOP ADDRESS]")
    tax_enabled = models.BooleanField(default=False)
    tax_rate_bps = models.PositiveIntegerField(
        default=0,
        help_text="Tax rate in basis points (e.g. 750 = 7.50%). Applied tax-exclusively.",
    )
    tax_label = models.CharField(max_length=32, default="VAT")
    reservation_expiry_hours = models.PositiveIntegerField(default=24)
    daily_report_time = models.TimeField(default=datetime.time(21, 0))
    daily_report_recipients = models.JSONField(default=list, blank=True)
    invoice_footer_note = models.TextField(
        blank=True,
        default="Thank you for doing business with Kwargana Biz Enterprise.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="system_setting_singleton_id_1"),
            models.CheckConstraint(
                condition=models.Q(tax_rate_bps__lte=5000),
                name="system_setting_tax_rate_bps_max_5000",
            ),
            models.CheckConstraint(
                condition=models.Q(reservation_expiry_hours__gte=1),
                name="system_setting_reservation_expiry_min_1",
            ),
        ]

    def __str__(self) -> str:
        return self.business_name

    @classmethod
    def get_solo(cls) -> SystemSetting:
        obj, _ = cls.objects.get_or_create(id=1)
        return obj

    def clean(self) -> None:
        if self.whatsapp_number_e164:
            self.whatsapp_number_e164 = normalize_nigerian_phone(self.whatsapp_number_e164)
        if self.tax_rate_bps > 5000:
            raise ValidationError({"tax_rate_bps": "Tax rate cannot exceed 50% (5000 bps)."})
        if self.reservation_expiry_hours < 1:
            raise ValidationError({"reservation_expiry_hours": "Must be at least 1 hour."})
