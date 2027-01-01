from __future__ import annotations

from rest_framework import serializers

from apps.catalog.serializers import ProductVariantNoCostSerializer
from apps.pos.models import PosDevice, PosHeldSale, PosShift
from apps.sales.models import PaymentMethod
from apps.sales.serializers import PublicSaleLineSerializer


class PosDeviceSerializer(serializers.ModelSerializer):
    class Meta:
        model = PosDevice
        fields = ["id", "business_unit", "device_code", "name", "is_active", "last_sync_at"]
        read_only_fields = ["id", "last_sync_at"]


class PosShiftSerializer(serializers.ModelSerializer):
    cashier_name = serializers.CharField(source="cashier.full_name", read_only=True)

    class Meta:
        model = PosShift
        fields = [
            "id",
            "business_unit",
            "cashier",
            "cashier_name",
            "device",
            "status",
            "opening_cash_kobo",
            "expected_cash_kobo",
            "counted_cash_kobo",
            "difference_kobo",
            "opened_at",
            "closed_at",
            "closing_note",
        ]
        read_only_fields = [
            "id",
            "cashier",
            "cashier_name",
            "status",
            "expected_cash_kobo",
            "counted_cash_kobo",
            "difference_kobo",
            "opened_at",
            "closed_at",
            "closing_note",
        ]


class CloseShiftRequestSerializer(serializers.Serializer):
    counted_cash_kobo = serializers.IntegerField(min_value=0)
    closing_note = serializers.CharField(required=False, allow_blank=True, default="")


class PosHeldSaleSerializer(serializers.ModelSerializer):
    class Meta:
        model = PosHeldSale
        fields = ["id", "business_unit", "shift", "label", "items_json", "created_at"]
        read_only_fields = ["id", "created_at"]


class PosSaleItemRequestSerializer(serializers.Serializer):
    variant_id = serializers.UUIDField()
    qty = serializers.DecimalField(max_digits=14, decimal_places=3)
    force_wholesale = serializers.BooleanField(required=False, default=False)


class PosSaleRequestSerializer(serializers.Serializer):
    client_uuid = serializers.UUIDField()
    business_unit = serializers.UUIDField()
    items = PosSaleItemRequestSerializer(many=True, allow_empty=False)
    payment_method = serializers.ChoiceField(choices=PaymentMethod.choices)
    discount_kobo = serializers.IntegerField(min_value=0, required=False, default=0)
    customer_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    customer_name = serializers.CharField(required=False, allow_blank=True, default="")
    shift_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    device_code = serializers.CharField(required=False, allow_blank=True, default="")
    offline_receipt_number = serializers.CharField(required=False, allow_blank=True, default="")
    is_offline_sale = serializers.BooleanField(required=False, default=False)
    offline_occurred_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    payment_reference = serializers.CharField(required=False, allow_blank=True, default="")


class PosSaleResponseSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    client_uuid = serializers.UUIDField()
    order_number = serializers.CharField()
    created = serializers.BooleanField()
    conflict_count = serializers.IntegerField()
    subtotal_kobo = serializers.IntegerField()
    discount_kobo = serializers.IntegerField()
    tax_kobo = serializers.IntegerField()
    total_kobo = serializers.IntegerField()
    lines = PublicSaleLineSerializer(many=True)


class PosSyncBatchRequestSerializer(serializers.Serializer):
    sales = PosSaleRequestSerializer(many=True, allow_empty=False)


class PosRejectedSaleSerializer(serializers.Serializer):
    """A sale in the batch that was not saved. The others in the batch still are."""

    client_uuid = serializers.CharField(allow_blank=True)
    detail = serializers.CharField()


class PosSyncBatchResponseSerializer(serializers.Serializer):
    synced_at = serializers.DateTimeField()
    results = PosSaleResponseSerializer(many=True)
    rejected = PosRejectedSaleSerializer(many=True)


class PosBootstrapUnitSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    receipt_prefix = serializers.CharField()
    max_discount_bps = serializers.IntegerField()


class PosBootstrapResponseSerializer(serializers.Serializer):
    business_name = serializers.CharField()
    contact_phone = serializers.CharField()
    physical_address = serializers.CharField()
    tax_enabled = serializers.BooleanField()
    tax_rate_bps = serializers.IntegerField()
    tax_label = serializers.CharField()
    units = PosBootstrapUnitSerializer(many=True)
    devices = PosDeviceSerializer(many=True)
    open_shifts = PosShiftSerializer(many=True)
    catalog = ProductVariantNoCostSerializer(many=True)
