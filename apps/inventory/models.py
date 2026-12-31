from __future__ import annotations

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models

from apps.business_units.models import BusinessUnit
from apps.catalog.models import ProductVariant


class MovementType(models.TextChoices):
    PURCHASE = "purchase", "Purchase"
    SALE = "sale", "Sale"
    RETURN = "return", "Return"
    ADJUSTMENT = "adjustment", "Adjustment"
    DAMAGE = "damage", "Damage"
    INTERNAL_USE = "internal_use", "Internal Use"
    PRODUCTION = "production", "Production"


class ManualMovementType(models.TextChoices):
    ADJUSTMENT = "adjustment", "Adjustment"
    DAMAGE = "damage", "Damage"
    INTERNAL_USE = "internal_use", "Internal Use"


class ReservationStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    DEDUCTED = "deducted", "Deducted"
    RELEASED = "released", "Released"


class ConflictStatus(models.TextChoices):
    OPEN = "open", "Open"
    RESOLVED = "resolved", "Resolved"


class StockBalance(models.Model):
    """Row-locked projection of current on-hand and reserved quantities per variant."""

    variant = models.OneToOneField(
        ProductVariant,
        primary_key=True,
        on_delete=models.CASCADE,
        related_name="stock_balance",
    )
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="stock_balances"
    )
    on_hand_qty = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0.000"))
    reserved_qty = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0.000"))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(reserved_qty__gte=Decimal("0")),
                name="stock_balance_reserved_qty_gte_0",
            )
        ]

    def __str__(self) -> str:
        return f"{self.variant.sku}: on_hand={self.on_hand_qty}, reserved={self.reserved_qty}"

    @property
    def available_qty(self) -> Decimal:
        return self.on_hand_qty - self.reserved_qty


class StockMovement(models.Model):
    """
    Immutable stock ledger entry.
    Invariant: StockBalance.on_hand_qty ALWAYS equals SUM(StockMovement.qty_delta) for that variant.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="stock_movements"
    )
    variant = models.ForeignKey(
        ProductVariant, on_delete=models.PROTECT, related_name="stock_movements"
    )
    movement_type = models.CharField(max_length=20, choices=MovementType.choices, db_index=True)
    qty_delta = models.DecimalField(max_digits=14, decimal_places=3)
    unit_cost_kobo = models.BigIntegerField(default=0)
    reason = models.TextField(blank=True, default="")
    source_type = models.CharField(max_length=64, blank=True, default="", db_index=True)
    source_id = models.UUIDField(null=True, blank=True, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="stock_movements",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(qty_delta=Decimal("0")),
                name="stock_movement_qty_delta_nonzero",
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost_kobo__gte=0),
                name="stock_movement_unit_cost_gte_0",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.movement_type} {self.qty_delta} x {self.variant.sku}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise PermissionError("StockMovement entries are immutable and cannot be updated.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("StockMovement entries are immutable and cannot be deleted.")


class StockReservation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="stock_reservations"
    )
    sale_id = models.UUIDField(db_index=True)
    sale_line_id = models.UUIDField(unique=True)
    variant = models.ForeignKey(
        ProductVariant, on_delete=models.PROTECT, related_name="stock_reservations"
    )
    qty = models.DecimalField(max_digits=14, decimal_places=3)
    status = models.CharField(
        max_length=16, choices=ReservationStatus.choices, default=ReservationStatus.ACTIVE, db_index=True
    )
    expires_at = models.DateTimeField(db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(qty__gt=Decimal("0")),
                name="stock_reservation_qty_gt_0",
            )
        ]

    def __str__(self) -> str:
        return f"Reservation {self.status}: {self.qty} x {self.variant.sku}"


class LowStockAlert(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="low_stock_alerts"
    )
    variant = models.ForeignKey(
        ProductVariant, on_delete=models.CASCADE, related_name="low_stock_alerts"
    )
    available_qty = models.DecimalField(max_digits=14, decimal_places=3)
    threshold_qty = models.DecimalField(max_digits=14, decimal_places=3)
    notified_emails = models.JSONField(default=list, blank=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="acknowledged_low_stock_alerts",
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Low stock: {self.variant.sku} ({self.available_qty} <= {self.threshold_qty})"


class OfflineStockConflict(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="offline_conflicts"
    )
    sale_id = models.UUIDField(db_index=True)
    sale_line_id = models.UUIDField(db_index=True)
    variant = models.ForeignKey(
        ProductVariant, on_delete=models.PROTECT, related_name="offline_conflicts"
    )
    sold_qty = models.DecimalField(max_digits=14, decimal_places=3)
    available_at_sync_qty = models.DecimalField(max_digits=14, decimal_places=3)
    shortfall_qty = models.DecimalField(max_digits=14, decimal_places=3)
    status = models.CharField(
        max_length=16, choices=ConflictStatus.choices, default=ConflictStatus.OPEN, db_index=True
    )
    resolution_note = models.TextField(blank=True, default="")
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="resolved_offline_conflicts",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"OfflineConflict {self.status}: {self.variant.sku} shortfall={self.shortfall_qty}"
