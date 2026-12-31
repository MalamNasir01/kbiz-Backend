from __future__ import annotations

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from apps.accounts.models import (
    CustomerProfile,
    User,
    UserBusinessUnitMembership,
    UserRole,
)
from apps.core.utils import normalize_nigerian_phone


class UnitMembershipSerializer(serializers.ModelSerializer):
    business_unit_name = serializers.CharField(source="business_unit.name", read_only=True)
    business_unit_slug = serializers.CharField(source="business_unit.slug", read_only=True)

    class Meta:
        model = UserBusinessUnitMembership
        fields = [
            "id",
            "business_unit",
            "business_unit_name",
            "business_unit_slug",
            "max_discount_bps",
        ]
        read_only_fields = ["id", "business_unit_name", "business_unit_slug"]


class UserMeSerializer(serializers.ModelSerializer):
    unit_memberships = UnitMembershipSerializer(many=True, read_only=True)
    can_view_costs_and_profit = serializers.BooleanField(read_only=True)

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "full_name",
            "phone_e164",
            "role",
            "is_active",
            "is_2fa_enabled",
            "can_view_costs_and_profit",
            "unit_memberships",
            "created_at",
        ]
        read_only_fields = fields


class LoginRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)
    totp_code = serializers.CharField(required=False, allow_blank=True)


class LoginResponseSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=["authenticated", "2fa_required", "2fa_setup_required"])
    user = UserMeSerializer(required=False, allow_null=True)


class TwoFactorSetupResponseSerializer(serializers.Serializer):
    secret = serializers.CharField()
    provisioning_uri = serializers.CharField()
    qr_code_data_uri = serializers.CharField()


class TwoFactorCodeSerializer(serializers.Serializer):
    code = serializers.CharField(min_length=4, max_length=16)


class TwoFactorEnableResponseSerializer(serializers.Serializer):
    status = serializers.CharField()
    recovery_codes = serializers.ListField(child=serializers.CharField())


class TwoFactorDisableSerializer(serializers.Serializer):
    password = serializers.CharField(write_only=True)
    code = serializers.CharField(min_length=4, max_length=16)


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True)

    def validate_new_password(self, value: str) -> str:
        validate_password(value)
        return value


class StaffUserCreateSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)

    class Meta:
        model = User
        fields = ["id", "email", "full_name", "phone_e164", "role", "password", "is_active"]
        read_only_fields = ["id"]

    def validate_password(self, value: str) -> str:
        validate_password(value)
        return value

    def validate_phone_e164(self, value: str) -> str:
        if not value:
            return ""
        try:
            return normalize_nigerian_phone(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc

    def create(self, validated_data):
        password = validated_data.pop("password")
        return User.objects.create_user(password=password, **validated_data)


class StaffUserUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["full_name", "phone_e164", "role", "is_active"]

    def validate_phone_e164(self, value: str) -> str:
        if not value:
            return ""
        try:
            return normalize_nigerian_phone(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc


class AssignUnitMembershipItemSerializer(serializers.Serializer):
    business_unit = serializers.UUIDField()
    max_discount_bps = serializers.IntegerField(min_value=0, max_value=10000, default=0)


class AssignUnitsSerializer(serializers.Serializer):
    memberships = AssignUnitMembershipItemSerializer(many=True)


class CashierDiscountLimitSerializer(serializers.Serializer):
    business_unit = serializers.UUIDField()
    max_discount_bps = serializers.IntegerField(min_value=0, max_value=10000)


class CustomerProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = CustomerProfile
        fields = [
            "id",
            "full_name",
            "phone_e164",
            "is_wholesale",
            "default_address",
            "state",
            "area_landmark",
            "notes",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_phone_e164(self, value: str) -> str:
        try:
            return normalize_nigerian_phone(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc


class CustomerSelfProfileSerializer(serializers.ModelSerializer):
    """Self-service profile for Customer role; is_wholesale is strictly read-only."""

    class Meta:
        model = CustomerProfile
        fields = [
            "id",
            "full_name",
            "phone_e164",
            "is_wholesale",
            "default_address",
            "state",
            "area_landmark",
        ]
        read_only_fields = ["id", "is_wholesale"]

    def validate_phone_e164(self, value: str) -> str:
        try:
            return normalize_nigerian_phone(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc


class StatusMessageSerializer(serializers.Serializer):
    status = serializers.CharField()
    detail = serializers.CharField(required=False)


class RoleChoiceReference:
    ROLES = UserRole
