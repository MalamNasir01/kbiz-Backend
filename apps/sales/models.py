from __future__ import annotations

import secrets
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.accounts.models import CustomerProfile
from apps.business_units.models import BusinessUnit
from apps.catalog.models import ProductVariant


class SaleChannel(models.TextChoices):
    WEBSITE = "website", "Website"
    POS = "pos", "POS"


class OrderStatus(models.TextChoices):
    NEW = "new", "New"
    CONFIRMED = "confirmed", "Confirmed"
    PACKED = "packed", "Packed"
    OUT_FOR_DELIVERY = "out_for_delivery", "Out for delivery"
    DELIVERED = "delivered", "Delivered"
    CANCELLED = "cancelled", "Cancelled"


class PaymentStatus(models.TextChoices):
    UNPAID = "unpaid", "Unpaid"
    PAID = "paid", "Paid"
    PARTIALLY_REFUNDED = "partially_refunded", "Partially refunded"
    REFUNDED = "refunded", "Refunded"


class PaymentMethod(models.TextChoices):
    CASH = "cash", "Cash"
    BANK_TRANSFER = "bank_transfer", "Bank transfer"
    CARD_TERMINAL = "card_terminal", "Card terminal"


class PricingTierChoice(models.TextChoices):
    RETAIL = "retail", "Retail"
    WHOLESALE = "wholesale", "Wholesale"


class DeliveryZone(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    state = models.CharField(max_length=80)
    area_name = models.CharField(max_length=120)
    fee_kobo = models.BigIntegerField()
    estimated_delivery = models.CharField(max_length=80, blank=True, default="1–3 business days")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["state", "area_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["state", "area_name"],
                name="unique_delivery_zone_state_area",
            ),
            models.CheckConstraint(
                condition=models.Q(fee_kobo__gte=0),
                name="delivery_zone_fee_kobo_gte_0",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.state} — {self.area_name}"


class Sale(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="sales"
    )
    checkout_group_id = models.UUIDField(null=True, blank=True, db_index=True)
    client_uuid = models.UUIDField(null=True, blank=True, unique=True)
    channel = models.CharField(
        max_length=16, choices=SaleChannel.choices, default=SaleChannel.WEBSITE, db_index=True
    )
    order_number = models.CharField(max_length=40, unique=True, blank=True, db_index=True)
    invoice_number = models.CharField(max_length=40, unique=True, null=True, blank=True)
    status = models.CharField(
        max_length=24, choices=OrderStatus.choices, default=OrderStatus.NEW, db_index=True
    )
    payment_status = models.CharField(
        max_length=24, choices=PaymentStatus.choices, default=PaymentStatus.UNPAID, db_index=True
    )

    customer = models.ForeignKey(
        CustomerProfile, null=True, blank=True, on_delete=models.SET_NULL, related_name="sales"
    )
    customer_name = models.CharField(max_length=160, blank=True, default="")
    customer_phone_e164 = models.CharField(max_length=20, blank=True, default="", db_index=True)
    delivery_zone = models.ForeignKey(
        DeliveryZone, null=True, blank=True, on_delete=models.SET_NULL, related_name="sales"
    )
    delivery_state = models.CharField(max_length=80, blank=True, default="")
    delivery_area = models.CharField(max_length=160, blank=True, default="")
    delivery_address = models.TextField(blank=True, default="")
    delivery_note = models.TextField(blank=True, default="")
    delivery_fee_kobo = models.BigIntegerField(
        null=True,
        blank=True,
        help_text="Null means 'delivery fee to be confirmed' by staff.",
    )

    subtotal_kobo = models.BigIntegerField(default=0)
    discount_kobo = models.BigIntegerField(default=0)
    tax_rate_bps = models.PositiveIntegerField(default=0)
    tax_kobo = models.BigIntegerField(default=0)
    total_kobo = models.BigIntegerField(default=0)

    reservation_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    receipt_print_count = models.PositiveIntegerField(default=0)

    # POS / offline metadata (used in Phase 5)
    shift_id = models.UUIDField(null=True, blank=True, db_index=True)
    device_code = models.CharField(max_length=16, blank=True, default="")
    is_offline_sale = models.BooleanField(default=False)
    offline_occurred_at = models.DateTimeField(null=True, blank=True)
    synced_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_sales",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.order_number} ({self.status} / {self.payment_status})"

    def save(self, *args, **kwargs):
        if not self.order_number:
            stamp = timezone.localdate().strftime("%Y%m%d")
            prefix = self.business_unit.receipt_prefix if self.business_unit_id else "KBZ"
            self.order_number = f"{prefix}-{stamp}-{secrets.token_hex(3).upper()}"
        return super().save(*args, **kwargs)

    def ensure_invoice_number(self) -> str:
        if not self.invoice_number:
            stamp = timezone.localdate().strftime("%Y%m%d")
            self.invoice_number = f"INV-{stamp}-{secrets.token_hex(3).upper()}"
            self.save(update_fields=["invoice_number", "updated_at"])
        return self.invoice_number


class SaleLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="lines")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="sale_lines")
    product_name_snapshot = models.CharField(max_length=180)
    variant_label_snapshot = models.CharField(max_length=80, blank=True, default="")
    sku_snapshot = models.CharField(max_length=64)
    qty = models.DecimalField(max_digits=14, decimal_places=3)
    pricing_tier = models.CharField(
        max_length=16, choices=PricingTierChoice.choices, default=PricingTierChoice.RETAIL
    )
    unit_price_kobo = models.BigIntegerField()
    unit_cost_kobo = models.BigIntegerField(
        default=0, help_text="Weighted average cost snapshot at time of sale."
    )
    discount_kobo = models.BigIntegerField(default=0)
    tax_kobo = models.BigIntegerField(default=0)
    line_total_kobo = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(qty__gt=Decimal("0")), name="sale_line_qty_gt_0"),
            models.CheckConstraint(
                condition=models.Q(unit_price_kobo__gte=0), name="sale_line_unit_price_gte_0"
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost_kobo__gte=0), name="sale_line_unit_cost_gte_0"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.qty} x {self.sku_snapshot}"


class Payment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sale = models.ForeignKey(Sale, on_delete=models.PROTECT, related_name="payments")
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="payments"
    )
    method = models.CharField(max_length=20, choices=PaymentMethod.choices)
    amount_kobo = models.BigIntegerField()
    provider = models.CharField(max_length=32, default="manual")
    reference = models.CharField(max_length=120, blank=True, default="")
    shift_id = models.UUIDField(null=True, blank=True, db_index=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="recorded_payments",
    )
    recorded_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-recorded_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount_kobo__gt=0), name="payment_amount_gt_0")
        ]

    def __str__(self) -> str:
        return f"{self.method} {self.amount_kobo} kobo for {self.sale.order_number}"


class Refund(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sale = models.ForeignKey(Sale, on_delete=models.PROTECT, related_name="refunds")
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="refunds"
    )
    refund_number = models.CharField(max_length=40, unique=True, blank=True)
    is_void = models.BooleanField(default=False)
    method = models.CharField(max_length=20, choices=PaymentMethod.choices)
    total_refund_kobo = models.BigIntegerField(default=0)
    reason = models.TextField()
    shift_id = models.UUIDField(null=True, blank=True, db_index=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="recorded_refunds",
    )
    recorded_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-recorded_at"]

    def __str__(self) -> str:
        return f"{self.refund_number} ({self.total_refund_kobo} kobo)"

    def save(self, *args, **kwargs):
        if not self.refund_number:
            stamp = timezone.localdate().strftime("%Y%m%d")
            self.refund_number = f"RFD-{stamp}-{secrets.token_hex(3).upper()}"
        return super().save(*args, **kwargs)


class RefundLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    refund = models.ForeignKey(Refund, on_delete=models.CASCADE, related_name="lines")
    sale_line = models.ForeignKey(SaleLine, on_delete=models.PROTECT, related_name="refund_lines")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="refund_lines")
    qty_refunded = models.DecimalField(max_digits=14, decimal_places=3)
    refund_amount_kobo = models.BigIntegerField()
    unit_cost_kobo = models.BigIntegerField(default=0)
    return_to_stock = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(qty_refunded__gt=Decimal("0")), name="refund_line_qty_gt_0"
            ),
            models.CheckConstraint(
                condition=models.Q(refund_amount_kobo__gte=0), name="refund_line_amount_gte_0"
            ),
        ]

    def __str__(self) -> str:
        return f"Refund {self.qty_refunded} x {self.variant.sku}"
