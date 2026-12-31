from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from apps.crops.models import (
    CropCostType,
    CropCycleCost,
    CropHarvestRecord,
    CropInputUsage,
    Field,
    PlantingCycle,
)


class FieldSerializer(serializers.ModelSerializer):
    class Meta:
        model = Field
        fields = ["id", "business_unit", "name", "area_value", "area_unit", "location_note", "is_active"]
        read_only_fields = ["id"]


class PlantingCycleSerializer(serializers.ModelSerializer):
    crop_field_name = serializers.CharField(source="field.name", read_only=True)

    class Meta:
        model = PlantingCycle
        fields = [
            "id",
            "business_unit",
            "field",
            "crop_field_name",
            "cycle_code",
            "crop_name",
            "area_planted",
            "planting_date",
            "expected_harvest_date",
            "actual_harvest_date",
            "status",
            "notes",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "crop_field_name",
            "cycle_code",
            "actual_harvest_date",
            "created_at",
        ]


class CropInputUsageSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="variant.sku", read_only=True)

    class Meta:
        model = CropInputUsage
        fields = ["id", "cycle", "variant", "sku", "qty_used", "usage_date", "notes", "created_at"]
        read_only_fields = fields


class CreateCropInputRequestSerializer(serializers.Serializer):
    variant = serializers.UUIDField()
    qty_used = serializers.DecimalField(max_digits=14, decimal_places=3, min_value=Decimal("0.001"))
    usage_date = serializers.DateField()
    notes = serializers.CharField(required=False, allow_blank=True, default="")


class CropCycleCostSerializer(serializers.ModelSerializer):
    class Meta:
        model = CropCycleCost
        fields = ["id", "cycle", "cost_type", "description", "amount_kobo", "cost_date", "created_at"]
        read_only_fields = fields


class CreateCropCycleCostRequestSerializer(serializers.Serializer):
    cost_type = serializers.ChoiceField(choices=CropCostType.choices)
    description = serializers.CharField(min_length=2, max_length=200)
    amount_kobo = serializers.IntegerField(min_value=0)
    cost_date = serializers.DateField()


class CropHarvestRecordSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="harvest_variant.sku", read_only=True)

    class Meta:
        model = CropHarvestRecord
        fields = [
            "id",
            "cycle",
            "harvest_variant",
            "sku",
            "harvested_qty",
            "loss_qty",
            "harvest_date",
            "notes",
            "created_at",
        ]
        read_only_fields = fields


class CreateCropHarvestRequestSerializer(serializers.Serializer):
    harvest_variant = serializers.UUIDField()
    harvested_qty = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0.001")
    )
    loss_qty = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0"), default=Decimal("0")
    )
    harvest_date = serializers.DateField()
    notes = serializers.CharField(required=False, allow_blank=True, default="")


class CycleSummaryResponseSerializer(serializers.Serializer):
    cycle_id = serializers.UUIDField()
    cycle_code = serializers.CharField()
    crop_name = serializers.CharField()
    status = serializers.CharField()
    area_planted = serializers.CharField()
    total_harvested_qty = serializers.CharField()
    total_loss_qty = serializers.CharField()
    yield_per_area = serializers.FloatField()
    total_input_cost_kobo = serializers.IntegerField(required=False)
    total_direct_cost_kobo = serializers.IntegerField(required=False)
    total_cost_kobo = serializers.IntegerField(required=False)
    total_revenue_kobo = serializers.IntegerField(required=False)
    profit_kobo = serializers.IntegerField(required=False)
