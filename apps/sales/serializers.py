from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from apps.catalog.models import Product, ProductVariant
from apps.catalog.pricing import stock_state_label
from apps.sales.models import (
    DeliveryZone,
    OrderStatus,
    Payment,
    PaymentMethod,
    Refund,
    RefundLine,
    Sale,
    SaleLine,
)


class DeliveryZoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliveryZone
        fields = ["id", "state", "area_name", "fee_kobo", "estimated_delivery", "is_active"]
        read_only_fields = ["id"]


class StorefrontVariantSerializer(serializers.ModelSerializer):
    uom_code = serializers.CharField(source="uom.code", read_only=True)
    stock_state = serializers.SerializerMethodField()

    class Meta:
        model = ProductVariant
        fields = [
            "id",
            "sku",
            "size_label",
            "uom_code",
            "image_url",
            "retail_price_kobo",
            "wholesale_price_kobo",
            "min_wholesale_qty",
            "stock_state",
        ]
        read_only_fields = fields

    def get_stock_state(self, obj: ProductVariant) -> str:
        bal = getattr(obj, "stock_balance", None)
        avail = bal.available_qty if bal else Decimal("0.000")
        return stock_state_label(avail, obj.low_stock_threshold)


class StorefrontProductSerializer(serializers.ModelSerializer):
    business_unit_name = serializers.CharField(source="business_unit.name", read_only=True)
    business_unit_slug = serializers.CharField(source="business_unit.slug", read_only=True)
    category_name = serializers.CharField(source="category.name", read_only=True)
    brand_name = serializers.CharField(source="brand.name", read_only=True, default=None)
    variants = StorefrontVariantSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "slug",
            "description",
            "colour",
            "image_url",
            "business_unit",
            "business_unit_name",
            "business_unit_slug",
            "category",
            "category_name",
            "brand",
            "brand_name",
            "variants",
        ]
        read_only_fields = fields


class CheckoutItemSerializer(serializers.Serializer):
    variant_id = serializers.UUIDField()
    qty = serializers.DecimalField(max_digits=14, decimal_places=3)


class StorefrontCheckoutRequestSerializer(serializers.Serializer):
    customer_name = serializers.CharField(min_length=2, max_length=160)
    customer_phone = serializers.CharField(min_length=7, max_length=32)
    delivery_address = serializers.CharField(min_length=5, max_length=500)
    delivery_state = serializers.CharField(min_length=2, max_length=80)
    delivery_area = serializers.CharField(min_length=2, max_length=160)
    delivery_note = serializers.CharField(required=False, allow_blank=True, default="")
    items = CheckoutItemSerializer(many=True, allow_empty=False)


class PublicSaleLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaleLine
        fields = [
            "id",
            "variant",
            "product_name_snapshot",
            "variant_label_snapshot",
            "sku_snapshot",
            "qty",
            "pricing_tier",
            "unit_price_kobo",
            "discount_kobo",
            "tax_kobo",
            "line_total_kobo",
        ]
        read_only_fields = fields


class AdminSaleLineSerializer(PublicSaleLineSerializer):
    class Meta(PublicSaleLineSerializer.Meta):
        fields = [*PublicSaleLineSerializer.Meta.fields, "unit_cost_kobo"]
        read_only_fields = fields


class PaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Payment
        fields = [
            "id",
            "sale",
            "method",
            "amount_kobo",
            "provider",
            "reference",
            "recorded_by",
            "recorded_at",
        ]
        read_only_fields = fields


class RefundLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = RefundLine
        fields = [
            "id",
            "sale_line",
            "variant",
            "qty_refunded",
            "refund_amount_kobo",
            "return_to_stock",
        ]
        read_only_fields = fields


class RefundSerializer(serializers.ModelSerializer):
    lines = RefundLineSerializer(many=True, read_only=True)

    class Meta:
        model = Refund
        fields = [
            "id",
            "refund_number",
            "is_void",
            "method",
            "total_refund_kobo",
            "reason",
            "recorded_by",
            "recorded_at",
            "lines",
        ]
        read_only_fields = fields


class PublicOrderSummarySerializer(serializers.ModelSerializer):
    business_unit_name = serializers.CharField(source="business_unit.name", read_only=True)
    lines = PublicSaleLineSerializer(many=True, read_only=True)

    class Meta:
        model = Sale
        fields = [
            "id",
            "order_number",
            "business_unit_name",
            "status",
            "payment_status",
            "delivery_state",
            "delivery_area",
            "delivery_fee_kobo",
            "subtotal_kobo",
            "discount_kobo",
            "tax_kobo",
            "total_kobo",
            "created_at",
            "lines",
        ]
        read_only_fields = fields


class StorefrontCheckoutResponseSerializer(serializers.Serializer):
    checkout_group_id = serializers.UUIDField()
    whatsapp_url = serializers.CharField()
    orders = PublicOrderSummarySerializer(many=True)


class AdminOrderSerializer(serializers.ModelSerializer):
    business_unit_name = serializers.CharField(source="business_unit.name", read_only=True)
    lines = AdminSaleLineSerializer(many=True, read_only=True)
    payments = PaymentSerializer(many=True, read_only=True)
    refunds = RefundSerializer(many=True, read_only=True)

    class Meta:
        model = Sale
        fields = [
            "id",
            "business_unit",
            "business_unit_name",
            "checkout_group_id",
            "channel",
            "order_number",
            "invoice_number",
            "status",
            "payment_status",
            "customer",
            "customer_name",
            "customer_phone_e164",
            "delivery_state",
            "delivery_area",
            "delivery_address",
            "delivery_note",
            "delivery_fee_kobo",
            "subtotal_kobo",
            "discount_kobo",
            "tax_rate_bps",
            "tax_kobo",
            "total_kobo",
            "reservation_expires_at",
            "receipt_print_count",
            "created_at",
            "lines",
            "payments",
            "refunds",
        ]
        read_only_fields = fields


class OrderTransitionRequestSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=OrderStatus.choices)
    return_to_stock = serializers.BooleanField(required=False, default=False)
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class UpdateDeliveryFeeSerializer(serializers.Serializer):
    delivery_fee_kobo = serializers.IntegerField(min_value=0)


class RecordPaymentRequestSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=PaymentMethod.choices)
    amount_kobo = serializers.IntegerField(min_value=1)
    reference = serializers.CharField(required=False, allow_blank=True, default="")


class RecordRefundLineRequestSerializer(serializers.Serializer):
    sale_line_id = serializers.UUIDField()
    qty_refunded = serializers.DecimalField(max_digits=14, decimal_places=3)
    refund_amount_kobo = serializers.IntegerField(min_value=0)
    return_to_stock = serializers.BooleanField()


class RecordRefundRequestSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=PaymentMethod.choices)
    reason = serializers.CharField(min_length=3, max_length=500)
    is_void = serializers.BooleanField(required=False, default=False)
    lines = RecordRefundLineRequestSerializer(many=True, allow_empty=False)


class ReceiptLineSerializer(serializers.Serializer):
    name = serializers.CharField()
    variant_label = serializers.CharField()
    sku = serializers.CharField()
    qty = serializers.CharField()
    unit_price_kobo = serializers.IntegerField()
    line_total_kobo = serializers.IntegerField()


class ReceiptResponseSerializer(serializers.Serializer):
    business_name = serializers.CharField()
    business_unit_name = serializers.CharField()
    contact_phone = serializers.CharField()
    physical_address = serializers.CharField()
    receipt_number = serializers.CharField()
    is_copy = serializers.BooleanField()
    print_count = serializers.IntegerField()
    printed_at = serializers.CharField()
    customer_name = serializers.CharField()
    payment_status = serializers.CharField()
    subtotal_kobo = serializers.IntegerField()
    discount_kobo = serializers.IntegerField()
    tax_kobo = serializers.IntegerField()
    delivery_fee_kobo = serializers.IntegerField(allow_null=True)
    total_kobo = serializers.IntegerField()
    footer_note = serializers.CharField()
    lines = ReceiptLineSerializer(many=True)
