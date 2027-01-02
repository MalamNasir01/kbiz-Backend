from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from apps.inventory.models import (
    LowStockAlert,
    ManualMovementType,
    MovementType,
    OfflineStockConflict,
    StockBalance,
    StockMovement,
)


class StockBalanceNoCostSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="variant.sku", read_only=True)
    product_name = serializers.CharField(source="variant.product.name", read_only=True)
    size_label = serializers.CharField(source="variant.size_label", read_only=True)
    uom_code = serializers.CharField(source="variant.uom.code", read_only=True)
    low_stock_threshold = serializers.DecimalField(
        source="variant.low_stock_threshold", max_digits=14, decimal_places=3, read_only=True
    )
    available_qty = serializers.DecimalField(max_digits=14, decimal_places=3, read_only=True)

    class Meta:
        model = StockBalance
        fields = [
            "variant",
            "business_unit",
            "sku",
            "product_name",
            "size_label",
            "uom_code",
            "on_hand_qty",
            "reserved_qty",
            "available_qty",
            "low_stock_threshold",
            "updated_at",
        ]
        read_only_fields = fields


class StockBalanceAdminSerializer(StockBalanceNoCostSerializer):
    buying_cost_kobo = serializers.IntegerField(source="variant.buying_cost_kobo", read_only=True)
    stock_value_kobo = serializers.SerializerMethodField()

    class Meta(StockBalanceNoCostSerializer.Meta):
        fields = [
            *StockBalanceNoCostSerializer.Meta.fields,
            "buying_cost_kobo",
            "stock_value_kobo",
        ]
        read_only_fields = fields

    def get_stock_value_kobo(self, obj: StockBalance) -> int:
        from apps.core.utils import multiply_kobo

        return multiply_kobo(obj.variant.buying_cost_kobo, max(obj.on_hand_qty, Decimal("0")))


class StockMovementNoCostSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="variant.sku", read_only=True)
    product_name = serializers.CharField(source="variant.product.name", read_only=True)
    created_by_email = serializers.EmailField(
        source="created_by.email", read_only=True, default=None
    )
    created_by_name = serializers.CharField(
        source="created_by.full_name", read_only=True, default=None
    )

    class Meta:
        model = StockMovement
        fields = [
            "id",
            "business_unit",
            "variant",
            "sku",
            "product_name",
            "movement_type",
            "qty_delta",
            "reason",
            "source_type",
            "source_id",
            "created_by",
            "created_by_email",
            "created_by_name",
            "created_at",
        ]
        read_only_fields = fields


class StockMovementAdminSerializer(StockMovementNoCostSerializer):
    class Meta(StockMovementNoCostSerializer.Meta):
        fields = [*StockMovementNoCostSerializer.Meta.fields, "unit_cost_kobo"]
        read_only_fields = fields


class ManualStockAdjustmentSerializer(serializers.Serializer):
    variant = serializers.UUIDField()
    movement_type = serializers.ChoiceField(choices=ManualMovementType.choices)
    qty_delta = serializers.DecimalField(max_digits=14, decimal_places=3)
    reason = serializers.CharField(min_length=3, max_length=500)

    def validate(self, attrs):
        if attrs["qty_delta"] == Decimal("0"):
            raise serializers.ValidationError({"qty_delta": "Quantity change cannot be zero."})
        if attrs["movement_type"] in {MovementType.DAMAGE, MovementType.INTERNAL_USE} and attrs["qty_delta"] > 0:
            raise serializers.ValidationError(
                {"qty_delta": "Damage and internal use movements must have a negative qty_delta."}
            )
        return attrs


class RestockSerializer(serializers.Serializer):
    variant = serializers.UUIDField()
    quantity = serializers.DecimalField(max_digits=14, decimal_places=3, min_value=Decimal("0.001"))
    unit_cost_kobo = serializers.IntegerField(
        min_value=0, required=False, allow_null=True, help_text="Leave out to keep the present cost."
    )
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class LowStockAlertSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="variant.sku", read_only=True)
    product_name = serializers.CharField(source="variant.product.name", read_only=True)

    class Meta:
        model = LowStockAlert
        fields = [
            "id",
            "business_unit",
            "variant",
            "sku",
            "product_name",
            "available_qty",
            "threshold_qty",
            "notified_emails",
            "acknowledged_by",
            "acknowledged_at",
            "created_at",
        ]
        read_only_fields = fields


class OfflineStockConflictSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="variant.sku", read_only=True)
    product_name = serializers.CharField(source="variant.product.name", read_only=True)

    class Meta:
        model = OfflineStockConflict
        fields = [
            "id",
            "business_unit",
            "sale_id",
            "sale_line_id",
            "variant",
            "sku",
            "product_name",
            "sold_qty",
            "available_at_sync_qty",
            "shortfall_qty",
            "status",
            "resolution_note",
            "resolved_by",
            "resolved_at",
            "created_at",
        ]
        read_only_fields = fields


class ResolveConflictSerializer(serializers.Serializer):
    resolution_note = serializers.CharField(min_length=3, max_length=500)


class ReconciliationResponseSerializer(serializers.Serializer):
    checked_count = serializers.IntegerField()
    discrepancy_count = serializers.IntegerField()
    is_reconciled = serializers.BooleanField()
    discrepancies = serializers.ListField(child=serializers.DictField())
