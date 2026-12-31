from __future__ import annotations

import secrets
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.business_units.models import BusinessUnit
from apps.catalog.models import ProductVariant


class FlockStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    COMPLETED = "completed", "Completed"
    CLOSED = "closed", "Closed"


class BirdEventType(models.TextChoices):
    SALE = "sale", "Sale"
    REMOVAL = "removal", "Removal"


class FlockBatch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="flock_batches"
    )
    batch_code = models.CharField(max_length=40, unique=True, blank=True)
    bird_type = models.CharField(max_length=80, help_text="e.g. Layers, Broilers, Noilers")
    source = models.CharField(max_length=160, blank=True, default="")
    arrival_date = models.DateField(default=timezone.localdate)
    starting_count = models.PositiveIntegerField()
    acquisition_cost_kobo = models.BigIntegerField(default=0)
    house = models.CharField(max_length=80, blank=True, default="")
    status = models.CharField(
        max_length=16, choices=FlockStatus.choices, default=FlockStatus.ACTIVE, db_index=True
    )
    bird_variant = models.ForeignKey(
        ProductVariant,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="poultry_bird_batches",
    )
    egg_variant = models.ForeignKey(
        ProductVariant,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="poultry_egg_batches",
    )
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-arrival_date", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(starting_count__gt=0),
                name="flock_batch_starting_count_gt_0",
            ),
            models.CheckConstraint(
                condition=models.Q(acquisition_cost_kobo__gte=0),
                name="flock_batch_acq_cost_gte_0",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.batch_code} ({self.bird_type})"

    def save(self, *args, **kwargs):
        if not self.batch_code:
            stamp = timezone.localdate().strftime("%Y%m%d")
            self.batch_code = f"FLK-{stamp}-{secrets.token_hex(2).upper()}"
        return super().save(*args, **kwargs)


class FlockDailyRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(FlockBatch, on_delete=models.CASCADE, related_name="daily_records")
    record_date = models.DateField(default=timezone.localdate, db_index=True)
    deaths_count = models.PositiveIntegerField(default=0)
    death_cause = models.CharField(max_length=200, blank=True, default="")

    feed_variant = models.ForeignKey(
        ProductVariant,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="poultry_feed_logs",
    )
    feed_qty_used = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0.000"))
    feed_cost_kobo = models.BigIntegerField(default=0)
    feed_movement_id = models.UUIDField(null=True, blank=True)

    egg_variant = models.ForeignKey(
        ProductVariant,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="poultry_egg_logs",
    )
    good_eggs_qty = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0.000"))
    broken_eggs_qty = models.DecimalField(
        max_digits=14, decimal_places=3, default=Decimal("0.000")
    )
    egg_unit_cost_kobo = models.BigIntegerField(default=0)
    egg_movement_id = models.UUIDField(null=True, blank=True)

    medication_note = models.TextField(blank=True, default="")
    medication_cost_kobo = models.BigIntegerField(default=0)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="poultry_daily_records",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-record_date", "-created_at"]

    def __str__(self) -> str:
        return f"{self.batch.batch_code} @ {self.record_date}"


class FlockBirdEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(FlockBatch, on_delete=models.CASCADE, related_name="bird_events")
    event_type = models.CharField(max_length=16, choices=BirdEventType.choices)
    count = models.PositiveIntegerField()
    revenue_kobo = models.BigIntegerField(default=0)
    reason = models.TextField(blank=True, default="")
    event_date = models.DateField(default=timezone.localdate)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="poultry_bird_events",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-event_date", "-created_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(count__gt=0), name="flock_bird_event_count_gt_0")
        ]

    def __str__(self) -> str:
        return f"{self.event_type} {self.count} birds ({self.batch.batch_code})"
