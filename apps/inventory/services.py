from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.business_units.models import UnitOfMeasure
from apps.catalog.models import ProductVariant
from apps.core.utils import round_kobo
from apps.inventory.models import (
    LowStockAlert,
    MovementType,
    ReservationStatus,
    StockBalance,
    StockMovement,
    StockReservation,
)


class InsufficientStockError(ValidationError):
    """Raised when an operation attempts to reserve or deduct more stock than available."""


def convert_uom_quantity(qty: Decimal, from_uom: UnitOfMeasure, to_uom: UnitOfMeasure) -> Decimal:
    """Convert quantity between compatible units sharing a base UOM (e.g. eggs <-> crates)."""
    if from_uom.id == to_uom.id:
        return qty
    from_base_id = from_uom.base_uom_id or from_uom.id
    to_base_id = to_uom.base_uom_id or to_uom.id
    if from_base_id != to_base_id:
        raise ValidationError(
            f"Cannot convert from '{from_uom.code}' to incompatible unit '{to_uom.code}'."
        )
    qty_in_base = qty * from_uom.conversion_factor
    return (qty_in_base / to_uom.conversion_factor).quantize(Decimal("0.001"))


def _validate_uom_quantity(variant: ProductVariant, qty: Decimal) -> None:
    if qty == Decimal("0"):
        raise ValidationError("Quantity cannot be zero.")
    if not variant.uom.allow_decimal and qty % Decimal("1") != Decimal("0"):
        raise ValidationError(
            f"Unit '{variant.uom.code}' for SKU {variant.sku} does not allow decimal quantities."
        )


def _evaluate_low_stock_latch(variant: ProductVariant, balance: StockBalance) -> LowStockAlert | None:
    """
    Trigger at most ONE alert per drop into low stock.
    Reset the latch automatically once available stock rises strictly above the threshold.
    """
    threshold = variant.low_stock_threshold
    available = balance.available_qty

    if threshold > Decimal("0") and available <= threshold:
        if not variant.low_stock_alert_active:
            variant.low_stock_alert_active = True
            variant.save(update_fields=["low_stock_alert_active", "updated_at"])

            owner_emails = list(
                User.objects.filter(role=UserRole.OWNER, is_active=True).values_list(
                    "email", flat=True
                )
            )
            manager_emails = list(
                UserBusinessUnitMembership.objects.filter(
                    business_unit_id=variant.business_unit_id,
                    user__role=UserRole.MANAGER,
                    user__is_active=True,
                ).values_list("user__email", flat=True)
            )
            recipients = sorted({e for e in owner_emails + manager_emails if e})

            alert = LowStockAlert.objects.create(
                business_unit_id=variant.business_unit_id,
                variant=variant,
                available_qty=available,
                threshold_qty=threshold,
                notified_emails=recipients,
            )
            if recipients:
                send_mail(
                    subject=f"Low Stock Alert: {variant.product.name} ({variant.sku})",
                    message=(
                        f"{variant.product.name} [{variant.sku}] has reached its low-stock level.\n"
                        f"Available quantity: {available} {variant.uom.code}\n"
                        f"Low-stock threshold: {threshold} {variant.uom.code}\n"
                    ),
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_list=recipients,
                    fail_silently=True,
                )
            return alert
    elif variant.low_stock_alert_active and (threshold == Decimal("0") or available > threshold):
        variant.low_stock_alert_active = False
        variant.save(update_fields=["low_stock_alert_active", "updated_at"])

    return None


def compute_weighted_average_cost(
    old_qty: Decimal, old_wac_kobo: int, incoming_qty: Decimal, incoming_cost_kobo: int
) -> int:
    """Weighted average cost in integer kobo. Handles negative old_qty cleanly."""
    effective_old_qty = max(old_qty, Decimal("0"))
    total_qty = effective_old_qty + incoming_qty
    if total_qty <= Decimal("0"):
        return incoming_cost_kobo
    weighted_total = (effective_old_qty * Decimal(old_wac_kobo)) + (
        incoming_qty * Decimal(incoming_cost_kobo)
    )
    return round_kobo(weighted_total / total_qty)


def record_stock_movement(
    *,
    variant_id: UUID,
    movement_type: str,
    qty_delta: Decimal,
    unit_cost_kobo: int | None = None,
    reason: str = "",
    source_type: str = "",
    source_id: UUID | None = None,
    actor: User | None = None,
    update_wac: bool = False,
    allow_negative: bool = False,
) -> StockMovement:
    """
    Atomically lock StockBalance, append an immutable StockMovement, update on_hand_qty,
    optionally recalculate WAC, and evaluate the low-stock alert latch.
    """
    with transaction.atomic():
        balance = (
            StockBalance.objects.select_for_update()
            .select_related("variant", "variant__uom", "variant__product")
            .get(variant_id=variant_id)
        )
        variant = balance.variant
        _validate_uom_quantity(variant, qty_delta)

        if qty_delta < Decimal("0") and not allow_negative and (balance.available_qty + qty_delta) < Decimal("0"):
            raise InsufficientStockError(
                f"Insufficient available stock for {variant.sku}: "
                f"available={balance.available_qty}, requested={abs(qty_delta)}."
            )

        effective_unit_cost = (
            variant.buying_cost_kobo if unit_cost_kobo is None else unit_cost_kobo
        )
        if effective_unit_cost < 0:
            raise ValidationError("unit_cost_kobo cannot be negative.")

        if update_wac and qty_delta > Decimal("0"):
            new_wac = compute_weighted_average_cost(
                balance.on_hand_qty, variant.buying_cost_kobo, qty_delta, effective_unit_cost
            )
            variant.buying_cost_kobo = new_wac
            variant.save(update_fields=["buying_cost_kobo", "updated_at"])

        movement = StockMovement.objects.create(
            business_unit_id=variant.business_unit_id,
            variant=variant,
            movement_type=movement_type,
            qty_delta=qty_delta,
            unit_cost_kobo=effective_unit_cost,
            reason=reason,
            source_type=source_type,
            source_id=source_id,
            created_by=actor if getattr(actor, "is_authenticated", False) else None,
        )

        balance.on_hand_qty = balance.on_hand_qty + qty_delta
        balance.save(update_fields=["on_hand_qty", "updated_at"])
        _evaluate_low_stock_latch(variant, balance)
        return movement


@dataclass(frozen=True)
class ReservationLineInput:
    sale_line_id: UUID
    variant_id: UUID
    qty: Decimal


def reserve_stock_lines(
    lines: list[ReservationLineInput],
    *,
    sale_id: UUID,
    expires_at: datetime,
) -> list[StockReservation]:
    """
    Atomically reserve stock for multiple order lines using deterministic variant_id
    lock ordering to prevent deadlocks and race conditions on the last item.
    """
    sorted_lines = sorted(lines, key=lambda item: str(item.variant_id))
    variant_ids = list(dict.fromkeys(line.variant_id for line in sorted_lines))

    with transaction.atomic():
        balances = {
            b.variant_id: b
            for b in StockBalance.objects.select_for_update()
            .select_related("variant", "variant__uom", "variant__product")
            .filter(variant_id__in=variant_ids)
            .order_by("variant_id")
        }
        reservations: list[StockReservation] = []
        for line in sorted_lines:
            balance = balances.get(line.variant_id)
            if balance is None:
                raise ValidationError(f"Stock balance missing for variant {line.variant_id}.")
            _validate_uom_quantity(balance.variant, line.qty)
            if line.qty <= Decimal("0"):
                raise ValidationError("Reservation quantity must be greater than zero.")
            if balance.available_qty < line.qty:
                raise InsufficientStockError(
                    f"Insufficient stock for {balance.variant.sku}: "
                    f"available={balance.available_qty}, requested={line.qty}."
                )
            balance.reserved_qty = balance.reserved_qty + line.qty
            balance.save(update_fields=["reserved_qty", "updated_at"])

            res = StockReservation.objects.create(
                business_unit_id=balance.business_unit_id,
                sale_id=sale_id,
                sale_line_id=line.sale_line_id,
                variant=balance.variant,
                qty=line.qty,
                status=ReservationStatus.ACTIVE,
                expires_at=expires_at,
            )
            _evaluate_low_stock_latch(balance.variant, balance)
            reservations.append(res)
        return reservations


def deduct_reservations_for_sale(sale_id: UUID, *, actor: User | None = None) -> list[StockMovement]:
    """Deduct active reservations when a website order transitions to Packed."""
    with transaction.atomic():
        active = list(
            StockReservation.objects.select_for_update()
            .filter(sale_id=sale_id, status=ReservationStatus.ACTIVE)
            .order_by("variant_id")
        )
        if not active:
            return []
        variant_ids = list(dict.fromkeys(r.variant_id for r in active))
        balances = {
            b.variant_id: b
            for b in StockBalance.objects.select_for_update()
            .select_related("variant", "variant__uom", "variant__product")
            .filter(variant_id__in=variant_ids)
            .order_by("variant_id")
        }
        now = timezone.now()
        movements: list[StockMovement] = []
        for res in active:
            bal = balances[res.variant_id]
            bal.reserved_qty = bal.reserved_qty - res.qty
            bal.on_hand_qty = bal.on_hand_qty - res.qty
            bal.save(update_fields=["reserved_qty", "on_hand_qty", "updated_at"])

            mv = StockMovement.objects.create(
                business_unit_id=res.business_unit_id,
                variant=bal.variant,
                movement_type=MovementType.SALE,
                qty_delta=-res.qty,
                unit_cost_kobo=bal.variant.buying_cost_kobo,
                reason="Order packed",
                source_type="order",
                source_id=sale_id,
                created_by=actor if getattr(actor, "is_authenticated", False) else None,
            )
            res.status = ReservationStatus.DEDUCTED
            res.resolved_at = now
            res.save(update_fields=["status", "resolved_at"])
            _evaluate_low_stock_latch(bal.variant, bal)
            movements.append(mv)
        return movements


def release_reservations_for_sale(sale_id: UUID) -> int:
    """
    Release active reservations for a cancelled or expired order exact-once.
    Returns number of reservations released.
    """
    with transaction.atomic():
        active = list(
            StockReservation.objects.select_for_update()
            .filter(sale_id=sale_id, status=ReservationStatus.ACTIVE)
            .order_by("variant_id")
        )
        if not active:
            return 0
        variant_ids = list(dict.fromkeys(r.variant_id for r in active))
        balances = {
            b.variant_id: b
            for b in StockBalance.objects.select_for_update()
            .select_related("variant", "variant__uom", "variant__product")
            .filter(variant_id__in=variant_ids)
            .order_by("variant_id")
        }
        now = timezone.now()
        for res in active:
            bal = balances[res.variant_id]
            bal.reserved_qty = bal.reserved_qty - res.qty
            bal.save(update_fields=["reserved_qty", "updated_at"])
            res.status = ReservationStatus.RELEASED
            res.resolved_at = now
            res.save(update_fields=["status", "resolved_at"])
            _evaluate_low_stock_latch(bal.variant, bal)
        return len(active)


def reconcile_stock(business_unit_id: UUID | None = None) -> dict[str, Any]:
    """Verify StockBalance.on_hand_qty == SUM(StockMovement.qty_delta) and reserved == active reservations."""
    qs = StockBalance.objects.select_related("variant").all()
    if business_unit_id:
        qs = qs.filter(business_unit_id=business_unit_id)

    movement_sums = dict(
        StockMovement.objects.values("variant_id")
        .annotate(total=Sum("qty_delta"))
        .values_list("variant_id", "total")
    )
    reservation_sums = dict(
        StockReservation.objects.filter(status=ReservationStatus.ACTIVE)
        .values("variant_id")
        .annotate(total=Sum("qty"))
        .values_list("variant_id", "total")
    )

    discrepancies: list[dict[str, Any]] = []
    checked = 0
    for bal in qs:
        checked += 1
        expected_on_hand = movement_sums.get(bal.variant_id) or Decimal("0.000")
        expected_reserved = reservation_sums.get(bal.variant_id) or Decimal("0.000")
        if bal.on_hand_qty != expected_on_hand or bal.reserved_qty != expected_reserved:
            discrepancies.append(
                {
                    "variant_id": str(bal.variant_id),
                    "sku": bal.variant.sku,
                    "balance_on_hand": str(bal.on_hand_qty),
                    "ledger_on_hand": str(expected_on_hand),
                    "balance_reserved": str(bal.reserved_qty),
                    "active_reserved": str(expected_reserved),
                }
            )
    return {
        "checked_count": checked,
        "discrepancy_count": len(discrepancies),
        "is_reconciled": len(discrepancies) == 0,
        "discrepancies": discrepancies,
    }
