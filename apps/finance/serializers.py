from __future__ import annotations

import uuid

from django.conf import settings
from rest_framework import serializers
from rest_framework.reverse import reverse

from apps.finance.models import Expense, ExpenseCategory

RECEIPT_SUFFIXES = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}


class ExpenseCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = ExpenseCategory
        fields = ["id", "business_unit", "name", "is_active"]
        read_only_fields = ["id"]


class PrivateReceiptField(serializers.ImageField):
    """Accepts an upload, and answers with the address of the view that checks who is asking."""

    def to_representation(self, value) -> str | None:
        if not value:
            return None
        return reverse(
            "expense-receipt",
            kwargs={"pk": value.instance.pk},
            request=self.context.get("request"),
        )


class ExpenseSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source="category.name", read_only=True)
    business_unit_name = serializers.CharField(source="business_unit.name", read_only=True)

    receipt_image = PrivateReceiptField(required=False, allow_null=True)

    class Meta:
        model = Expense
        fields = [
            "id",
            "business_unit",
            "business_unit_name",
            "category",
            "category_name",
            "amount_kobo",
            "expense_date",
            "note",
            "receipt_image",
            "receipt_url",
            "created_by",
            "created_at",
        ]
        read_only_fields = ["id", "category_name", "business_unit_name", "created_by", "created_at"]

    def validate_amount_kobo(self, value: int) -> int:
        if value < 0:
            raise serializers.ValidationError("Expense amount cannot be negative.")
        return value

    def validate_receipt_image(self, image):
        if image is None:
            return image
        allowed = getattr(settings, "ALLOWED_IMAGE_CONTENT_TYPES", {"image/jpeg", "image/png", "image/webp"})
        max_bytes = getattr(settings, "MAX_IMAGE_UPLOAD_BYTES", 5 * 1024 * 1024)
        content_type = getattr(image, "content_type", "")
        if content_type and content_type not in allowed:
            raise serializers.ValidationError("Receipt image must be JPEG, PNG, or WebP.")
        if image.size > max_bytes:
            raise serializers.ValidationError("Receipt image exceeds maximum size of 5 MB.")
        pil_image = getattr(image, "image", None)
        if pil_image is not None and getattr(pil_image, "format", None) not in {"JPEG", "PNG", "WEBP"}:
            raise serializers.ValidationError("Receipt image format must be JPEG, PNG, or WebP.")
        # Keep nothing from the sender's file name, and let the ending match the real format
        suffix = RECEIPT_SUFFIXES[pil_image.format] if pil_image is not None else ".jpg"
        image.name = f"{uuid.uuid4().hex}{suffix}"
        return image
