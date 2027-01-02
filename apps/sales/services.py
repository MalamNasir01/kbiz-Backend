from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from urllib.parse import quote
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounts.models import CustomerProfile, User
from apps.audit.services import record_audit_event
from apps.business_units.models import SystemSetting
from apps.catalog.models import ProductVariant
from apps.catalog.pricing import resolve_unit_price
from apps.core.utils import apply_bps, multiply_kobo, normalize_nigerian_phone
from apps.inventory.models import MovementType
from apps.inventory.services import (
    ReservationLineInput,
    deduct_reservations_for_sale,
    record_stock_movement,
    release_reservations_for_sale,
    reserve_stock_lines,
)
from apps.sales.models import (
    DeliveryZone,
    OrderStatus,
    Payment,
    PaymentStatus,
    Refund,
    RefundLine,
    Sale,
    SaleChannel,
    SaleLine,
)
from apps.sales.payments import PaymentRequest, get_payment_provider

ALLOWED_ORDER_TRANSITIONS: dict[str, set[str]] = {
    OrderStatus.NEW: {OrderStatus.CONFIRMED, OrderStatus.CANCELLED},
    OrderStatus.CONFIRMED: {OrderStatus.PACKED, OrderStatus.CANCELLED},
    OrderStatus.PACKED: {OrderStatus.OUT_FOR_DELIVERY, OrderStatus.CANCELLED},
    OrderStatus.OUT_FOR_DELIVERY: {OrderStatus.DELIVERED, OrderStatus.CANCELLED},
    OrderStatus.DELIVERED: set(),
    OrderStatus.CANCELLED: set(),
}


def format_naira(kobo: int) -> str:
    sign = "-" if kobo < 0 else ""
    abs_val = abs(kobo)
    return f"{sign}₦{abs_val // 100:,}.{abs_val % 100:02d}"


def build_whatsapp_checkout_url(sales: list[Sale], whatsapp_number_e164: str) -> str:
    """
    Build click-to-chat WhatsApp link containing order number(s), items, and total.
    Explicitly omits delivery address because it is already stored safely with the order.
    """
    lines: list[str] = ["Hello Kwargana Biz Enterprise, I just placed an order:"]
    grand_total = 0
    any_fee_tbc = False
    fee_order = next((s for s in sales if s.delivery_fee_kobo != 0), None)

    for sale in sales:
        lines.append(f"\nOrder: {sale.order_number} ({sale.business_unit.name})")
        for item in sale.lines.all():
            label = f" ({item.variant_label_snapshot})" if item.variant_label_snapshot else ""
            lines.append(
                f"- {item.qty.normalize()} x {item.product_name_snapshot}{label}: {format_naira(item.line_total_kobo)}"
            )
        if sale.delivery_fee_kobo is None:
            any_fee_tbc = True
            lines.append("Delivery fee: To be confirmed")
        elif sale.delivery_fee_kobo == 0 and fee_order is not None:
            lines.append(f"Delivery fee: Included in order {fee_order.order_number}")
        else:
            lines.append(f"Delivery fee: {format_naira(sale.delivery_fee_kobo)}")
        grand_total += sale.total_kobo

    lines.append(f"\nTotal: {format_naira(grand_total)}" + (" (+ delivery fee TBC)" if any_fee_tbc else ""))
    message = "\n".join(lines)
    digits = "".join(ch for ch in whatsapp_number_e164 if ch.isdigit())
    if digits:
        return f"https://wa.me/{digits}?text={quote(message)}"
    return f"https://wa.me/?text={quote(message)}"


@dataclass(frozen=True)
class CheckoutItemInput:
    variant_id: UUID
    qty: Decimal


@dataclass(frozen=True)
class CheckoutResult:
    checkout_group_id: UUID
    orders: list[Sale]
    whatsapp_url: str


def create_website_checkout(
    *,
    customer_name: str,
    customer_phone: str,
    delivery_address: str,
    delivery_state: str,
    delivery_area: str,
    delivery_note: str = "",
    items: list[CheckoutItemInput],
    user: User | None = None,
) -> CheckoutResult:
    if not items:
        raise ValidationError("Your cart is empty.")

    phone_e164 = normalize_nigerian_phone(customer_phone)
    setting = SystemSetting.get_solo()
    tax_rate_bps = setting.tax_rate_bps if setting.tax_enabled else 0
    expires_at = timezone.now() + timedelta(hours=setting.reservation_expiry_hours)

    # Aggregate duplicate variant IDs in cart
    qty_by_variant: dict[UUID, Decimal] = defaultdict(lambda: Decimal("0"))
    for item in items:
        if item.qty <= Decimal("0"):
            raise ValidationError("Item quantity must be greater than zero.")
        qty_by_variant[item.variant_id] += item.qty

    variants = {
        v.id: v
        for v in ProductVariant.objects.select_related("product", "business_unit", "uom")
        .filter(
            id__in=qty_by_variant.keys(),
            is_active=True,
            product__is_active=True,
            product__is_published_online=True,
            business_unit__is_active=True,
            business_unit__sells_online=True,
        )
    }
    missing = [str(vid) for vid in qty_by_variant if vid not in variants]
    if missing:
        raise ValidationError(f"One or more products are unavailable online: {', '.join(missing)}")

    # Group by business unit so every order strictly belongs to ONE business unit
    grouped: dict[UUID, list[tuple[ProductVariant, Decimal]]] = defaultdict(list)
    for vid, qty in qty_by_variant.items():
        v = variants[vid]
        grouped[v.business_unit_id].append((v, qty))

    zone = DeliveryZone.objects.filter(
        is_active=True,
        state__iexact=delivery_state.strip(),
        area_name__iexact=delivery_area.strip(),
    ).first()

    checkout_group_id = uuid.uuid4()
    created_orders: list[Sale] = []

    with transaction.atomic():
        customer, _ = CustomerProfile.objects.get_or_create(
            phone_e164=phone_e164,
            defaults={
                "full_name": customer_name.strip(),
                "default_address": delivery_address.strip(),
                "state": delivery_state.strip(),
                "area_landmark": delivery_area.strip(),
            },
        )
        customer_is_wholesale = customer.is_wholesale

        for unit_id, unit_items in grouped.items():
            # One checkout is one delivery: only its first order carries the fee
            delivery_fee = 0 if created_orders else (zone.fee_kobo if zone else None)
            sale = Sale.objects.create(
                business_unit_id=unit_id,
                checkout_group_id=checkout_group_id,
                channel=SaleChannel.WEBSITE,
                status=OrderStatus.NEW,
                payment_status=PaymentStatus.UNPAID,
                customer=customer,
                customer_name=customer_name.strip(),
                customer_phone_e164=phone_e164,
                delivery_zone=zone,
                delivery_state=delivery_state.strip(),
                delivery_area=delivery_area.strip(),
                delivery_address=delivery_address.strip(),
                delivery_note=delivery_note.strip(),
                delivery_fee_kobo=delivery_fee,
                tax_rate_bps=tax_rate_bps,
                reservation_expires_at=expires_at,
                created_by=user if getattr(user, "is_authenticated", False) else None,
            )

            subtotal = 0
            tax_total = 0
            reservation_inputs: list[ReservationLineInput] = []

            for variant, qty in unit_items:
                resolved = resolve_unit_price(
                    variant, qty, customer_is_wholesale=customer_is_wholesale
                )
                line_sub = multiply_kobo(resolved.unit_price_kobo, qty)
                line_tax = apply_bps(line_sub, tax_rate_bps) if tax_rate_bps else 0
                line_total = line_sub + line_tax

                sale_line = SaleLine.objects.create(
                    sale=sale,
                    variant=variant,
                    product_name_snapshot=variant.product.name,
                    variant_label_snapshot=variant.size_label,
                    sku_snapshot=variant.sku,
                    qty=qty,
                    pricing_tier=resolved.pricing_tier,
                    unit_price_kobo=resolved.unit_price_kobo,
                    unit_cost_kobo=variant.buying_cost_kobo,
                    tax_kobo=line_tax,
                    line_total_kobo=line_total,
                )
                subtotal += line_sub
                tax_total += line_tax
                reservation_inputs.append(
                    ReservationLineInput(
                        sale_line_id=sale_line.id,
                        variant_id=variant.id,
                        qty=qty,
                    )
                )

            reserve_stock_lines(reservation_inputs, sale_id=sale.id, expires_at=expires_at)

            sale.subtotal_kobo = subtotal
            sale.tax_kobo = tax_total
            sale.total_kobo = subtotal + tax_total + (delivery_fee or 0)
            sale.save(update_fields=["subtotal_kobo", "tax_kobo", "total_kobo", "updated_at"])
            created_orders.append(sale)

    # Prefetch lines + business_unit for WhatsApp link formatting
    refreshed = list(
        Sale.objects.select_related("business_unit")
        .prefetch_related("lines")
        .filter(id__in=[o.id for o in created_orders])
    )
    whatsapp_url = build_whatsapp_checkout_url(refreshed, setting.whatsapp_number_e164)
    return CheckoutResult(
        checkout_group_id=checkout_group_id,
        orders=refreshed,
        whatsapp_url=whatsapp_url,
    )


def update_order_delivery_fee(sale: Sale, fee_kobo: int, *, actor: User) -> Sale:
    if fee_kobo < 0:
        raise ValidationError("Delivery fee cannot be negative.")
    with transaction.atomic():
        locked = Sale.objects.select_for_update().get(id=sale.id)
        if locked.status in {OrderStatus.DELIVERED, OrderStatus.CANCELLED}:
            raise ValidationError("Cannot change delivery fee on a delivered or cancelled order.")
        before = locked.delivery_fee_kobo
        locked.delivery_fee_kobo = fee_kobo
        locked.total_kobo = locked.subtotal_kobo - locked.discount_kobo + locked.tax_kobo + fee_kobo
        locked.save(update_fields=["delivery_fee_kobo", "total_kobo", "updated_at"])
        record_audit_event(
            actor=actor,
            action="order.delivery_fee_updated",
            entity_type="Sale",
            entity_id=locked.id,
            business_unit_id=locked.business_unit_id,
            before_data={"delivery_fee_kobo": before},
            after_data={
                "order": locked.order_number,
                "delivery_fee_kobo": fee_kobo,
                "total_kobo": locked.total_kobo,
            },
        )
        return locked


def _move_delivery_fee_to_sibling(cancelled: Sale, *, actor: User | None) -> None:
    """
    One checkout pays for delivery once, on one order. If that order is cancelled,
    the fee moves to another unpaid order still going out, so it is not lost.
    """
    if (
        cancelled.checkout_group_id is None
        or cancelled.delivery_fee_kobo == 0
        or cancelled.payment_status != PaymentStatus.UNPAID
    ):
        return
    siblings = Sale.objects.select_for_update().filter(
        checkout_group_id=cancelled.checkout_group_id,
        channel=SaleChannel.WEBSITE,
    )
    others = [s for s in siblings.order_by("created_at") if s.id != cancelled.id]
    going_out = [
        s for s in others if s.status not in {OrderStatus.CANCELLED, OrderStatus.DELIVERED}
    ]
    if any(s.delivery_fee_kobo != 0 for s in going_out):
        return
    target = next((s for s in going_out if s.payment_status == PaymentStatus.UNPAID), None)
    if target is None:
        return
    fee = cancelled.delivery_fee_kobo
    target.delivery_fee_kobo = fee
    target.total_kobo = target.subtotal_kobo - target.discount_kobo + target.tax_kobo + (fee or 0)
    target.save(update_fields=["delivery_fee_kobo", "total_kobo", "updated_at"])
    record_audit_event(
        actor=actor,
        action="order.delivery_fee_updated",
        entity_type="Sale",
        entity_id=target.id,
        business_unit_id=target.business_unit_id,
        before_data={"delivery_fee_kobo": 0},
        after_data={
            "order": target.order_number,
            "delivery_fee_kobo": fee,
            "total_kobo": target.total_kobo,
            "moved_from_order": cancelled.order_number,
        },
    )


def transition_order_status(
    sale: Sale,
    new_status: str,
    *,
    actor: User | None,
    return_to_stock: bool = False,
    reason: str = "",
) -> Sale:
    with transaction.atomic():
        locked = Sale.objects.select_for_update().prefetch_related("lines").get(id=sale.id)
        old_status = locked.status
        if new_status not in ALLOWED_ORDER_TRANSITIONS.get(old_status, set()):
            raise ValidationError(
                f"Cannot transition order from '{old_status}' to '{new_status}'."
            )

        if new_status == OrderStatus.PACKED:
            deduct_reservations_for_sale(locked.id, actor=actor)
        elif new_status == OrderStatus.CANCELLED:
            if old_status in {OrderStatus.NEW, OrderStatus.CONFIRMED}:
                release_reservations_for_sale(locked.id)
            elif old_status in {OrderStatus.PACKED, OrderStatus.OUT_FOR_DELIVERY} and return_to_stock:
                for line in locked.lines.all():
                    record_stock_movement(
                        variant_id=line.variant_id,
                        movement_type=MovementType.RETURN,
                        qty_delta=line.qty,
                        unit_cost_kobo=line.unit_cost_kobo,
                        reason=reason or f"Returned from cancelled order {locked.order_number}",
                        source_type="order_cancel",
                        source_id=locked.id,
                        actor=actor,
                    )

        locked.status = new_status
        locked.save(update_fields=["status", "updated_at"])
        if new_status == OrderStatus.CANCELLED:
            _move_delivery_fee_to_sibling(locked, actor=actor)
        record_audit_event(
            actor=actor,
            action="order.status_changed",
            entity_type="Sale",
            entity_id=locked.id,
            business_unit_id=locked.business_unit_id,
            before_data={"status": old_status},
            after_data={
                "order": locked.order_number,
                "status": new_status,
                "return_to_stock": return_to_stock,
            },
        )
        return locked


def record_sale_payment(
    sale: Sale,
    *,
    method: str,
    amount_kobo: int,
    actor: User | None,
    reference: str = "",
    provider_code: str = "manual",
    shift_id: UUID | None = None,
) -> Payment:
    if amount_kobo <= 0:
        raise ValidationError("Payment amount must be greater than zero.")
    provider = get_payment_provider(provider_code)
    with transaction.atomic():
        locked = Sale.objects.select_for_update().get(id=sale.id)
        if locked.status == OrderStatus.CANCELLED:
            raise ValidationError("Cannot record payment for a cancelled order.")
        payment = provider.record_payment(
            PaymentRequest(
                sale=locked,
                method=method,
                amount_kobo=amount_kobo,
                recorded_by=actor,
                reference=reference,
                shift_id=shift_id,
            )
        )
        total_paid = (
            Payment.objects.filter(sale=locked).aggregate(total=Sum("amount_kobo"))["total"] or 0
        )
        if total_paid >= locked.total_kobo and locked.payment_status == PaymentStatus.UNPAID:
            locked.payment_status = PaymentStatus.PAID
            locked.save(update_fields=["payment_status", "updated_at"])
        record_audit_event(
            actor=actor,
            action="payment.recorded",
            entity_type="Payment",
            entity_id=payment.id,
            business_unit_id=locked.business_unit_id,
            after_data={
                "sale_id": str(locked.id),
                "order": locked.order_number,
                "method": method,
                "amount_kobo": amount_kobo,
            },
        )
        return payment


@dataclass(frozen=True)
class RefundLineInput:
    sale_line_id: UUID
    qty_refunded: Decimal
    refund_amount_kobo: int
    return_to_stock: bool


def record_sale_refund(
    sale: Sale,
    *,
    lines: list[RefundLineInput],
    method: str,
    reason: str,
    actor: User,
    is_void: bool = False,
    shift_id: UUID | None = None,
) -> Refund:
    if not lines:
        raise ValidationError("At least one refund line is required.")

    with transaction.atomic():
        locked = Sale.objects.select_for_update().prefetch_related("lines").get(id=sale.id)
        if locked.payment_status == PaymentStatus.UNPAID:
            raise ValidationError("Cannot refund an unpaid sale.")

        sale_lines_by_id = {sl.id: sl for sl in locked.lines.all()}
        already_refunded_qty = dict(
            RefundLine.objects.filter(sale_line__sale=locked)
            .values("sale_line_id")
            .annotate(total=Sum("qty_refunded"))
            .values_list("sale_line_id", "total")
        )

        total_refund_kobo = 0
        refund = Refund.objects.create(
            sale=locked,
            business_unit_id=locked.business_unit_id,
            is_void=is_void,
            method=method,
            reason=reason.strip(),
            shift_id=shift_id,
            recorded_by=actor,
        )

        for item in lines:
            sl = sale_lines_by_id.get(item.sale_line_id)
            if sl is None:
                raise ValidationError(f"Sale line {item.sale_line_id} does not belong to this sale.")
            prev_qty = already_refunded_qty.get(sl.id) or Decimal("0")
            if item.qty_refunded <= Decimal("0") or (prev_qty + item.qty_refunded) > sl.qty:
                raise ValidationError(
                    f"Refund quantity {item.qty_refunded} exceeds remaining refundable quantity for {sl.sku_snapshot}."
                )
            if item.refund_amount_kobo < 0:
                raise ValidationError("Refund amount cannot be negative.")

            RefundLine.objects.create(
                refund=refund,
                sale_line=sl,
                variant_id=sl.variant_id,
                qty_refunded=item.qty_refunded,
                refund_amount_kobo=item.refund_amount_kobo,
                unit_cost_kobo=sl.unit_cost_kobo,
                return_to_stock=item.return_to_stock,
            )
            total_refund_kobo += item.refund_amount_kobo

            # Explicit staff choice: return items to stock ONLY when return_to_stock=True
            if item.return_to_stock:
                record_stock_movement(
                    variant_id=sl.variant_id,
                    movement_type=MovementType.RETURN,
                    qty_delta=item.qty_refunded,
                    unit_cost_kobo=sl.unit_cost_kobo,
                    reason=f"Refund {refund.refund_number}: {reason}",
                    source_type="refund",
                    source_id=refund.id,
                    actor=actor,
                )

        paid_total = (
            Payment.objects.filter(sale=locked).aggregate(total=Sum("amount_kobo"))["total"] or 0
        )
        all_refunded_total = (
            Refund.objects.filter(sale=locked).aggregate(total=Sum("total_refund_kobo"))["total"]
            or 0
        ) + total_refund_kobo
        if all_refunded_total > paid_total:
            raise ValidationError("Total refunded amount cannot exceed total paid amount.")

        refund.total_refund_kobo = total_refund_kobo
        refund.save(update_fields=["total_refund_kobo"])

        locked.payment_status = (
            PaymentStatus.REFUNDED
            if all_refunded_total >= paid_total
            else PaymentStatus.PARTIALLY_REFUNDED
        )
        locked.save(update_fields=["payment_status", "updated_at"])

        record_audit_event(
            actor=actor,
            action="refund.recorded",
            entity_type="Refund",
            entity_id=refund.id,
            business_unit_id=locked.business_unit_id,
            after_data={
                "sale_id": str(locked.id),
                "order": locked.order_number,
                "refund_number": refund.refund_number,
                "total_refund_kobo": total_refund_kobo,
                "payment_status": locked.payment_status,
            },
        )
        return refund


def expire_unconfirmed_orders() -> int:
    """
    Find all unconfirmed website orders past reservation_expires_at, cancel them,
    and release reserved stock exact-once. Safe for Cloud Run Job retries.
    """
    now = timezone.now()
    expired_ids = list(
        Sale.objects.filter(
            channel=SaleChannel.WEBSITE,
            status=OrderStatus.NEW,
            reservation_expires_at__lte=now,
        ).values_list("id", flat=True)
    )
    expired_count = 0
    for sale_id in expired_ids:
        with transaction.atomic():
            locked = Sale.objects.select_for_update(skip_locked=True).filter(
                id=sale_id,
                status=OrderStatus.NEW,
                reservation_expires_at__lte=now,
            ).first()
            if not locked:
                continue
            release_reservations_for_sale(locked.id)
            locked.status = OrderStatus.CANCELLED
            locked.save(update_fields=["status", "updated_at"])
            _move_delivery_fee_to_sibling(locked, actor=None)
            record_audit_event(
                actor=None,
                action="order.reservation_expired",
                entity_type="Sale",
                entity_id=locked.id,
                business_unit_id=locked.business_unit_id,
                after_data={"order": locked.order_number, "status": OrderStatus.CANCELLED},
            )
            expired_count += 1
    return expired_count
