from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from apps.business_units.models import BusinessUnit, SystemSetting, UnitOfMeasure
from apps.core.utils import normalize_nigerian_phone


class BusinessUnitSerializer(serializers.ModelSerializer):
    class Meta:
        model = BusinessUnit
        fields = [
            "id",
            "name",
            "slug",
            "description",
            "sells_online",
            "enable_poultry",
            "enable_crops",
            "receipt_prefix",
            "is_active",
            "sort_order",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_receipt_prefix(self, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned or not cleaned.isalnum() or len(cleaned) > 6:
            raise serializers.ValidationError("Receipt prefix must be 1–6 alphanumeric characters.")
        return cleaned


class PublicBusinessUnitSerializer(serializers.ModelSerializer):
    class Meta:
        model = BusinessUnit
        fields = ["id", "name", "slug", "description", "sort_order"]
        read_only_fields = fields


class UnitOfMeasureSerializer(serializers.ModelSerializer):
    base_uom_code = serializers.CharField(source="base_uom.code", read_only=True, default=None)

    class Meta:
        model = UnitOfMeasure
        fields = [
            "id",
            "business_unit",
            "name",
            "code",
            "allow_decimal",
            "base_uom",
            "base_uom_code",
            "conversion_factor",
            "is_active",
            "created_at",
        ]
        read_only_fields = ["id", "base_uom_code", "created_at"]

    def validate_conversion_factor(self, value):
        if value <= 0:
            raise serializers.ValidationError("Conversion factor must be greater than zero.")
        return value


class SystemSettingSerializer(serializers.ModelSerializer):
    class Meta:
        model = SystemSetting
        fields = [
            "business_name",
            "whatsapp_number_e164",
            "contact_phone",
            "contact_email",
            "physical_address",
            "tax_enabled",
            "tax_rate_bps",
            "tax_label",
            "reservation_expiry_hours",
            "daily_report_time",
            "daily_report_recipients",
            "invoice_footer_note",
            "updated_at",
        ]
        read_only_fields = ["updated_at"]

    def validate_whatsapp_number_e164(self, value: str) -> str:
        if not value:
            return ""
        try:
            return normalize_nigerian_phone(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc

    def validate_daily_report_recipients(self, value):
        if not isinstance(value, list) or not all(isinstance(v, str) and "@" in v for v in value):
            raise serializers.ValidationError("Must be a list of valid email addresses.")
        return value


class PublicStorefrontConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = SystemSetting
        fields = [
            "business_name",
            "whatsapp_number_e164",
            "contact_phone",
            "contact_email",
            "physical_address",
            "tax_enabled",
            "tax_rate_bps",
            "tax_label",
        ]
        read_only_fields = fields
