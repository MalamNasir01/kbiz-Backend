from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from apps.accounts.models import (
    CustomerProfile,
    User,
    UserBusinessUnitMembership,
    UserRole,
)
from apps.accounts.permissions import assert_unit_access
from apps.audit.services import record_audit_event
from apps.business_units.models import SystemSetting
from apps.catalog.models import ProductVariant
from apps.catalog.pricing import resolve_unit_price
from apps.core.utils import apply_bps, multiply_kobo
from apps.inventory.models import (
    ConflictStatus,
    MovementType,
    OfflineStockConflict,
    StockBalance,
)
from apps.inventory.services import record_stock_movement
from apps.pos.models import PosDevice, PosShift, ShiftStatus
from apps.sales.models import (
    OrderStatus,
    Payment,
    PaymentMethod,
    PaymentStatus,
    Refund,
    Sale,
    SaleChannel,
    SaleLine,
)
from apps.sales.payments import PaymentRequest, get_payment_provider
from apps.sales.services import format_naira


@dataclass(frozen=True)
class PosSaleLineInput:
    variant_id: UUID
    qty: Decimal
    force_wholesale: bool = False


@dataclass(frozen=True)
class PosSaleResult:
    sale: Sale
    created: bool
    conflict_count: int


def _max_discount_bps_for_user(user: User, business_unit_id: UUID) -> int:
    if user.role in {UserRole.OWNER, UserRole.MANAGER}:
        return 10000
    membership = UserBusinessUnitMembership.objects.filter(
        user=user, business_unit_id=business_unit_id
    ).first()
    return membership.max_discount_bps if membership else 0


def process_pos_sale(
    *,
    business_unit_id: UUID,
    items: list[PosSaleLineInput],
    payment_method: str,
    actor: User,
    client_uuid: UUID,
    discount_kobo: int = 0,
    customer_id: UUID | None = None,
    customer_name: str = "",
    shift_id: UUID | None = None,
    device_code: str = "",
    offline_receipt_number: str = "",
    is_offline_sale: bool = False,
    offline_occurred_at: datetime | None = None,
    payment_reference: str = "",
) -> PosSaleResult:
    """
    Create a POS counter sale with strict client_uuid idempotency.
    - Syncing the same client_uuid 3 times creates 1 Sale and 1 StockMovement per line.
    - Offline oversells are kept, allowed to dip on_hand_qty temporarily negative
      (preserving on_hand == SUM(movements)), and flagged in OfflineStockConflict.
    """
    assert_unit_access(actor, business_unit_id)

    # Fast idempotency short-circuit
    existing = Sale.objects.prefetch_related("lines").filter(client_uuid=client_uuid).first()
    if existing:
        existing_conflicts = OfflineStockConflict.objects.filter(sale_id=existing.id).count()
        return PosSaleResult(sale=existing, created=False, conflict_count=existing_conflicts)

    if not items:
        raise ValidationError("Sale must contain at least one item.")
    if discount_kobo < 0:
        raise ValidationError("Discount cannot be negative.")

    setting = SystemSetting.get_solo()
    tax_rate_bps = setting.tax_rate_bps if setting.tax_enabled else 0

    if shift_id and not PosShift.objects.filter(id=shift_id).exists():
        raise ValidationError("The cash shift for this sale was not found.")

    customer: CustomerProfile | None = None
    if customer_id:
        customer = CustomerProfile.objects.filter(id=customer_id).first()

    variants = {
        v.id: v
        for v in ProductVariant.objects.select_related("product", "uom").filter(
            id__in=[i.variant_id for i in items],
            business_unit_id=business_unit_id,
            is_active=True,
        )
    }
    missing = [str(i.variant_id) for i in items if i.variant_id not in variants]
    if missing:
        raise ValidationError(f"Unknown or inactive variant(s) in this unit: {', '.join(missing)}")

    # Pre-validate subtotal and cashier discount limit
    subtotal_kobo = 0
    priced_lines: list[tuple[ProductVariant, Decimal, int, str]] = []
    for item in items:
        if item.qty <= Decimal("0"):
            raise ValidationError("Item quantity must be greater than zero.")
        v = variants[item.variant_id]
        use_ws = bool(item.force_wholesale or (customer and customer.is_wholesale))
        resolved = resolve_unit_price(v, item.qty, customer_is_wholesale=use_ws)
        line_sub = multiply_kobo(resolved.unit_price_kobo, item.qty)
        subtotal_kobo += line_sub
        priced_lines.append((v, item.qty, resolved.unit_price_kobo, resolved.pricing_tier))

    if discount_kobo > subtotal_kobo:
        raise ValidationError("Discount cannot exceed subtotal.")

    max_bps = _max_discount_bps_for_user(actor, business_unit_id)
    max_allowed_discount = apply_bps(subtotal_kobo, max_bps)
    if discount_kobo > max_allowed_discount:
        raise PermissionDenied(
            f"Discount exceeds your limit of {max_bps / 100:g}% ({format_naira(max_allowed_discount)})."
        )

    taxable_amount = subtotal_kobo - discount_kobo
    tax_kobo = apply_bps(taxable_amount, tax_rate_bps) if tax_rate_bps else 0
    total_kobo = taxable_amount + tax_kobo

    receipt_number = offline_receipt_number.strip().upper()
    if receipt_number and Sale.objects.filter(order_number=receipt_number).exists():
        # Avoid clash if another device somehow sent the same string
        receipt_number = ""

    now = timezone.now()
    occurred_at = offline_occurred_at or now
    provider = get_payment_provider("manual")

    try:
        with transaction.atomic():
            # Double-check inside transaction for concurrent retry safety
            existing_tx = Sale.objects.filter(client_uuid=client_uuid).first()
            if existing_tx:
                cnt = OfflineStockConflict.objects.filter(sale_id=existing_tx.id).count()
                return PosSaleResult(sale=existing_tx, created=False, conflict_count=cnt)

            sale = Sale.objects.create(
                business_unit_id=business_unit_id,
                client_uuid=client_uuid,
                channel=SaleChannel.POS,
                order_number=receipt_number,
                status=OrderStatus.DELIVERED,
                payment_status=PaymentStatus.PAID,
                customer=customer,
                customer_name=(customer.full_name if customer else customer_name.strip())
                or "Walk-in Customer",
                customer_phone_e164=customer.phone_e164 if customer else "",
                subtotal_kobo=subtotal_kobo,
                discount_kobo=discount_kobo,
                tax_rate_bps=tax_rate_bps,
                tax_kobo=tax_kobo,
                total_kobo=total_kobo,
                shift_id=shift_id,
                device_code=device_code.strip().upper(),
                is_offline_sale=is_offline_sale,
                offline_occurred_at=offline_occurred_at,
                synced_at=now if is_offline_sale else None,
                created_by=actor,
            )

            conflict_count = 0
            for v, qty, unit_price, tier in priced_lines:
                line_sub = multiply_kobo(unit_price, qty)
                sale_line = SaleLine.objects.create(
                    sale=sale,
                    variant=v,
                    product_name_snapshot=v.product.name,
                    variant_label_snapshot=v.size_label,
                    sku_snapshot=v.sku,
                    qty=qty,
                    pricing_tier=tier,
                    unit_price_kobo=unit_price,
                    unit_cost_kobo=v.buying_cost_kobo,
                    line_total_kobo=line_sub,
                )

                # Inspect available stock under row lock before deducting
                bal = StockBalance.objects.select_for_update().get(variant_id=v.id)
                available_before = bal.available_qty
                if is_offline_sale and available_before < qty:
                    shortfall = qty - max(available_before, Decimal("0"))
                    OfflineStockConflict.objects.create(
                        business_unit_id=business_unit_id,
                        sale_id=sale.id,
                        sale_line_id=sale_line.id,
                        variant=v,
                        sold_qty=qty,
                        available_at_sync_qty=available_before,
                        shortfall_qty=shortfall,
                        status=ConflictStatus.OPEN,
                    )
                    conflict_count += 1

                record_stock_movement(
                    variant_id=v.id,
                    movement_type=MovementType.SALE,
                    qty_delta=-qty,
                    unit_cost_kobo=v.buying_cost_kobo,
                    reason=f"POS sale {sale.order_number}" + (" (offline sync)" if is_offline_sale else ""),
                    source_type="pos_sale",
                    source_id=sale.id,
                    actor=actor,
                    allow_negative=is_offline_sale,
                )

            provider.record_payment(
                PaymentRequest(
                    sale=sale,
                    method=payment_method,
                    amount_kobo=total_kobo,
                    recorded_by=actor,
                    reference=payment_reference,
                    shift_id=shift_id,
                    recorded_at=occurred_at,
                )
            )
            record_audit_event(
                actor=actor,
                action="pos.sale_made",
                entity_type="Sale",
                entity_id=sale.id,
                business_unit_id=business_unit_id,
                after_data={
                    "order": sale.order_number,
                    "items": ", ".join(
                        f"{qty.normalize():f} x {v.product.name} {v.size_label}".strip()
                        for v, qty, _, _ in priced_lines
                    ),
                    "discount_kobo": discount_kobo,
                    "total_kobo": total_kobo,
                    "paid_by": payment_method,
                },
            )

            if device_code:
                PosDevice.objects.filter(device_code=device_code.strip().upper()).update(
                    last_sync_at=now
                )

            if is_offline_sale and offline_occurred_at is not None:
                from apps.reports.services import mark_affected_daily_reports_stale

                mark_affected_daily_reports_stale(offline_occurred_at)

            return PosSaleResult(sale=sale, created=True, conflict_count=conflict_count)
    except IntegrityError:
        existing_race = Sale.objects.filter(client_uuid=client_uuid).first()
        if existing_race is None:
            raise
        cnt = OfflineStockConflict.objects.filter(sale_id=existing_race.id).count()
        return PosSaleResult(sale=existing_race, created=False, conflict_count=cnt)


def close_pos_shift(
    shift: PosShift,
    *,
    counted_cash_kobo: int,
    closing_note: str,
    actor: User,
) -> PosShift:
    if counted_cash_kobo < 0:
        raise ValidationError("Counted cash cannot be negative.")
    with transaction.atomic():
        locked = PosShift.objects.select_for_update().get(id=shift.id)
        if locked.status != ShiftStatus.OPEN:
            raise ValidationError("This shift is already closed.")

        cash_in = (
            Payment.objects.filter(shift_id=locked.id, method=PaymentMethod.CASH).aggregate(
                total=Sum("amount_kobo")
            )["total"]
            or 0
        )
        cash_out = (
            Refund.objects.filter(shift_id=locked.id, method=PaymentMethod.CASH).aggregate(
                total=Sum("total_refund_kobo")
            )["total"]
            or 0
        )
        expected = locked.opening_cash_kobo + cash_in - cash_out
        locked.expected_cash_kobo = expected
        locked.counted_cash_kobo = counted_cash_kobo
        locked.difference_kobo = counted_cash_kobo - expected
        locked.status = ShiftStatus.CLOSED
        locked.closed_at = timezone.now()
        locked.closing_note = closing_note.strip()
        locked.save(
            update_fields=[
                "expected_cash_kobo",
                "counted_cash_kobo",
                "difference_kobo",
                "status",
                "closed_at",
                "closing_note",
            ]
        )
        record_audit_event(
            actor=actor,
            action="pos.shift_closed",
            entity_type="PosShift",
            entity_id=locked.id,
            business_unit_id=locked.business_unit_id,
            after_data={
                "opening_cash_kobo": locked.opening_cash_kobo,
                "expected_cash_kobo": locked.expected_cash_kobo,
                "counted_cash_kobo": locked.counted_cash_kobo,
                "difference_kobo": locked.difference_kobo,
            },
        )
        return locked
