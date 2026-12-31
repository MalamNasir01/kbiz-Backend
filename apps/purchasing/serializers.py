from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers

from apps.core.utils import multiply_kobo, normalize_nigerian_phone
from apps.purchasing.models import Purchase, PurchaseLine, Supplier


class SupplierSerializer(serializers.ModelSerializer):
    class Meta:
        model = Supplier
        fields = [
            "id",
            "business_unit",
            "name",
            "phone_e164",
            "email",
            "address",
            "notes",
            "is_active",
            "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def validate_phone_e164(self, value: str) -> str:
        if not value:
            return ""
        try:
            return normalize_nigerian_phone(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc


class PurchaseLineSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="variant.sku", read_only=True)
    product_name = serializers.CharField(source="variant.product.name", read_only=True)

    class Meta:
        model = PurchaseLine
        fields = ["id", "variant", "sku", "product_name", "qty", "unit_cost_kobo", "line_cost_kobo"]
        read_only_fields = ["id", "sku", "product_name", "line_cost_kobo"]


class PurchaseSerializer(serializers.ModelSerializer):
    supplier_name = serializers.CharField(source="supplier.name", read_only=True)
    lines = PurchaseLineSerializer(many=True)

    class Meta:
        model = Purchase
        fields = [
            "id",
            "business_unit",
            "supplier",
            "supplier_name",
            "reference_number",
            "status",
            "total_cost_kobo",
            "notes",
            "received_at",
            "received_by",
            "created_by",
            "created_at",
            "lines",
        ]
        read_only_fields = [
            "id",
            "supplier_name",
            "reference_number",
            "status",
            "total_cost_kobo",
            "received_at",
            "received_by",
            "created_by",
            "created_at",
        ]

    def validate(self, attrs):
        lines = attrs.get("lines", [])
        if not lines:
            raise serializers.ValidationError({"lines": "At least one purchase line is required."})
        unit = attrs["business_unit"]
        for line in lines:
            variant = line["variant"]
            if variant.business_unit_id != unit.id:
                raise serializers.ValidationError(
                    {"lines": f"Variant {variant.sku} does not belong to the selected business unit."}
                )
            if line["qty"] <= 0:
                raise serializers.ValidationError({"lines": "Quantity must be greater than zero."})
            if line["unit_cost_kobo"] < 0:
                raise serializers.ValidationError({"lines": "Unit cost cannot be negative."})
        return attrs

    def create(self, validated_data):
        lines_data = validated_data.pop("lines")
        with transaction.atomic():
            total = 0
            purchase = Purchase.objects.create(**validated_data)
            for line_data in lines_data:
                line_cost = multiply_kobo(line_data["unit_cost_kobo"], line_data["qty"])
                PurchaseLine.objects.create(
                    purchase=purchase,
                    variant=line_data["variant"],
                    qty=line_data["qty"],
                    unit_cost_kobo=line_data["unit_cost_kobo"],
                    line_cost_kobo=line_cost,
                )
                total += line_cost
            purchase.total_cost_kobo = total
            purchase.save(update_fields=["total_cost_kobo"])
            return purchase
