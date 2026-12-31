from __future__ import annotations

import secrets
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.business_units.models import BusinessUnit
from apps.catalog.models import ProductVariant


class AreaUnit(models.TextChoices):
    HECTARE = "hectare", "Hectare"
    ACRE = "acre", "Acre"
    PLOT = "plot", "Plot"
    SQM = "sqm", "Square Meter"


class CycleStatus(models.TextChoices):
    PLANNED = "planned", "Planned"
    GROWING = "growing", "Growing"
    HARVESTING = "harvesting", "Harvesting"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"


class CropCostType(models.TextChoices):
    LABOUR = "labour", "Labour"
    LAND_PREP = "land_prep", "Land Preparation"
    IRRIGATION = "irrigation", "Irrigation"
    TRANSPORT = "transport", "Transport"
    OTHER = "other", "Other"


class Field(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="crop_fields"
    )
    name = models.CharField(max_length=120)
    area_value = models.DecimalField(max_digits=10, decimal_places=3)
    area_unit = models.CharField(max_length=16, choices=AreaUnit.choices, default=AreaUnit.HECTARE)
    location_note = models.CharField(max_length=200, blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(area_value__gt=Decimal("0")), name="crop_field_area_gt_0"
            )
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.area_value} {self.area_unit})"


class PlantingCycle(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="planting_cycles"
    )
    field = models.ForeignKey(Field, on_delete=models.PROTECT, related_name="planting_cycles")
    cycle_code = models.CharField(max_length=40, unique=True, blank=True)
    crop_name = models.CharField(max_length=120)
    area_planted = models.DecimalField(max_digits=10, decimal_places=3)
    planting_date = models.DateField(default=timezone.localdate)
    expected_harvest_date = models.DateField()
    actual_harvest_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=16, choices=CycleStatus.choices, default=CycleStatus.GROWING, db_index=True
    )
    allocated_wip_kobo = models.BigIntegerField(
        default=0,
        help_text="Cumulative WIP cost already absorbed into harvested stock to prevent double allocation.",
    )
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-planting_date", "-created_at"]

    def __str__(self) -> str:
        return f"{self.cycle_code} — {self.crop_name}"

    def save(self, *args, **kwargs):
        if not self.cycle_code:
            stamp = timezone.localdate().strftime("%Y%m%d")
            self.cycle_code = f"CRP-{stamp}-{secrets.token_hex(2).upper()}"
        return super().save(*args, **kwargs)


class CropInputUsage(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    cycle = models.ForeignKey(PlantingCycle, on_delete=models.CASCADE, related_name="input_usages")
    variant = models.ForeignKey(
        ProductVariant, on_delete=models.PROTECT, related_name="crop_input_usages"
    )
    qty_used = models.DecimalField(max_digits=14, decimal_places=3)
    unit_cost_kobo = models.BigIntegerField(default=0)
    total_cost_kobo = models.BigIntegerField(default=0)
    usage_date = models.DateField(default=timezone.localdate)
    stock_movement_id = models.UUIDField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="crop_input_usages",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-usage_date", "-created_at"]

    def __str__(self) -> str:
        return f"{self.qty_used} x {self.variant.sku} on {self.cycle.cycle_code}"


class CropCycleCost(models.Model):
    """Direct cycle cost (labour, irrigation, etc.) capitalized into cycle WIP, NOT general P&L expense."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    cycle = models.ForeignKey(PlantingCycle, on_delete=models.CASCADE, related_name="direct_costs")
    cost_type = models.CharField(max_length=20, choices=CropCostType.choices)
    description = models.CharField(max_length=200)
    amount_kobo = models.BigIntegerField()
    cost_date = models.DateField(default=timezone.localdate)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="crop_cycle_costs",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-cost_date", "-created_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount_kobo__gte=0), name="crop_cost_gte_0")
        ]

    def __str__(self) -> str:
        return f"{self.cost_type}: {self.amount_kobo} kobo ({self.cycle.cycle_code})"


class CropHarvestRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    cycle = models.ForeignKey(PlantingCycle, on_delete=models.CASCADE, related_name="harvests")
    harvest_variant = models.ForeignKey(
        ProductVariant, on_delete=models.PROTECT, related_name="crop_harvests"
    )
    harvested_qty = models.DecimalField(max_digits=14, decimal_places=3)
    loss_qty = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0.000"))
    unit_cost_kobo = models.BigIntegerField(default=0)
    harvest_date = models.DateField(default=timezone.localdate)
    stock_movement_id = models.UUIDField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="crop_harvests",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-harvest_date", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(harvested_qty__gt=Decimal("0")), name="crop_harvest_qty_gt_0"
            )
        ]

    def __str__(self) -> str:
        return f"Harvest {self.harvested_qty} x {self.harvest_variant.sku}"
