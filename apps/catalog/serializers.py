from __future__ import annotations

from decimal import Decimal
from typing import Any

from rest_framework import serializers

from apps.business_units.models import BusinessUnit, UnitOfMeasure
from apps.catalog.models import Brand, Category, Product, ProductVariant
from apps.catalog.pricing import stock_state_label


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "business_unit", "name", "slug", "parent", "sort_order", "is_active"]
        read_only_fields = ["id"]
        # The slug is made from the name, so the model keeps it unique
        extra_kwargs = {"slug": {"required": False}}
        validators: list = []

    def validate(self, attrs):
        unit = attrs.get("business_unit") or getattr(self.instance, "business_unit", None)
        parent = attrs["parent"] if "parent" in attrs else getattr(self.instance, "parent", None)
        name = attrs.get("name", getattr(self.instance, "name", ""))
        others = Category.objects.filter(business_unit=unit)
        if self.instance:
            others = others.exclude(pk=self.instance.pk)
        if parent is not None:
            if parent.business_unit_id != unit.id:
                raise serializers.ValidationError({"parent": "Choose a category from the same business."})
            if parent.parent_id or (self.instance and self.instance.children.exists()):
                raise serializers.ValidationError({"parent": "A sub-category cannot hold another one."})
            if self.instance and parent.pk == self.instance.pk:
                raise serializers.ValidationError({"parent": "A category cannot sit inside itself."})
        if others.filter(parent=parent, name__iexact=name).exists():
            raise serializers.ValidationError({"name": f"You already have a category called {name}."})
        if attrs.get("slug") and others.filter(slug=attrs["slug"]).exists():
            raise serializers.ValidationError({"slug": "Another category already uses this."})
        return attrs


class BrandSerializer(serializers.ModelSerializer):
    class Meta:
        model = Brand
        fields = ["id", "business_unit", "name", "slug", "is_active"]
        read_only_fields = ["id"]


class ProductVariantNoCostSerializer(serializers.ModelSerializer):
    """Safe serializer for Cashiers, Farm Staff, and Storefront — physically omits buying_cost_kobo."""

    product_name = serializers.CharField(source="product.name", read_only=True)
    category_name = serializers.CharField(source="product.category.name", read_only=True)
    colour = serializers.CharField(source="product.colour", read_only=True)
    uom_code = serializers.CharField(source="uom.code", read_only=True)
    uom_allow_decimal = serializers.BooleanField(source="uom.allow_decimal", read_only=True)
    on_hand_qty = serializers.SerializerMethodField()
    reserved_qty = serializers.SerializerMethodField()
    available_qty = serializers.SerializerMethodField()
    stock_state = serializers.SerializerMethodField()

    class Meta:
        model = ProductVariant
        fields = [
            "id",
            "product",
            "product_name",
            "category_name",
            "colour",
            "business_unit",
            "sku",
            "barcode",
            "size_label",
            "uom",
            "uom_code",
            "uom_allow_decimal",
            "image_url",
            "retail_price_kobo",
            "wholesale_price_kobo",
            "min_wholesale_qty",
            "low_stock_threshold",
            "on_hand_qty",
            "reserved_qty",
            "available_qty",
            "stock_state",
            "is_active",
        ]
        read_only_fields = [
            "id",
            "product_name",
            "business_unit",
            "uom_code",
            "uom_allow_decimal",
            "on_hand_qty",
            "reserved_qty",
            "available_qty",
            "stock_state",
        ]

    def to_representation(self, instance: ProductVariant) -> dict[str, Any]:
        # A size without its own picture shows its product's photo
        data = super().to_representation(instance)
        data["image_url"] = data["image_url"] or instance.product.image_url
        return data

    def _balance(self, obj: ProductVariant):
        return getattr(obj, "stock_balance", None)

    def get_on_hand_qty(self, obj: ProductVariant) -> str:
        bal = self._balance(obj)
        return str(bal.on_hand_qty if bal else Decimal("0.000"))

    def get_reserved_qty(self, obj: ProductVariant) -> str:
        bal = self._balance(obj)
        return str(bal.reserved_qty if bal else Decimal("0.000"))

    def get_available_qty(self, obj: ProductVariant) -> str:
        bal = self._balance(obj)
        return str(bal.available_qty if bal else Decimal("0.000"))

    def get_stock_state(self, obj: ProductVariant) -> str:
        bal = self._balance(obj)
        avail = bal.available_qty if bal else Decimal("0.000")
        return stock_state_label(avail, obj.low_stock_threshold)


class ProductVariantAdminSerializer(ProductVariantNoCostSerializer):
    """Owner & Manager serializer including buying_cost_kobo (WAC)."""

    class Meta(ProductVariantNoCostSerializer.Meta):
        fields = [
            *ProductVariantNoCostSerializer.Meta.fields,
            "buying_cost_kobo",
            "low_stock_alert_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            *ProductVariantNoCostSerializer.Meta.read_only_fields,
            "low_stock_alert_active",
            "created_at",
            "updated_at",
        ]


class ProductSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source="category.name", read_only=True)
    brand_name = serializers.CharField(source="brand.name", read_only=True, default=None)
    business_unit_name = serializers.CharField(source="business_unit.name", read_only=True)
    variants = ProductVariantNoCostSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        fields = [
            "id",
            "business_unit",
            "business_unit_name",
            "category",
            "category_name",
            "brand",
            "brand_name",
            "name",
            "slug",
            "description",
            "colour",
            "image_url",
            "is_published_online",
            "is_active",
            "variants",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "business_unit_name",
            "category_name",
            "brand_name",
            "variants",
            "created_at",
            "updated_at",
        ]

    def validate(self, attrs):
        unit = attrs.get("business_unit") or getattr(self.instance, "business_unit", None)
        cat = attrs.get("category") or getattr(self.instance, "category", None)
        if unit and cat and cat.business_unit_id != unit.id:
            raise serializers.ValidationError(
                {"category": "Category must belong to the selected business unit."}
            )
        return attrs


class ProductAdminSerializer(ProductSerializer):
    variants = ProductVariantAdminSerializer(many=True, read_only=True)


class NewSizeSerializer(serializers.Serializer):
    size_label = serializers.CharField(max_length=64, allow_blank=True, default="")
    quantity = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0"), default=Decimal("0")
    )
    retail_price_kobo = serializers.IntegerField(min_value=1)
    wholesale_price_kobo = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    min_wholesale_qty = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("1"), default=Decimal("1")
    )
    buying_cost_kobo = serializers.IntegerField(min_value=0, default=0)
    low_stock_threshold = serializers.DecimalField(
        max_digits=14, decimal_places=3, min_value=Decimal("0"), default=Decimal("0")
    )


class NewProductSerializer(serializers.Serializer):
    """A product with its sizes, prices and opening stock, saved together or not at all."""

    business_unit = serializers.PrimaryKeyRelatedField(queryset=BusinessUnit.objects.filter(is_active=True))
    category = serializers.PrimaryKeyRelatedField(queryset=Category.objects.all())
    name = serializers.CharField(max_length=180)
    colour = serializers.CharField(max_length=64, allow_blank=True, default="")
    description = serializers.CharField(allow_blank=True, default="")
    is_published_online = serializers.BooleanField(default=True)
    uom_code = serializers.CharField(default="tin")
    sizes = NewSizeSerializer(many=True, allow_empty=False)

    def validate(self, attrs):
        if attrs["category"].business_unit_id != attrs["business_unit"].id:
            raise serializers.ValidationError({"category": "Choose a category from this business."})
        uom = UnitOfMeasure.objects.filter(
            code=attrs.pop("uom_code"), business_unit__isnull=True, is_active=True
        ).first()
        if uom is None:
            raise serializers.ValidationError({"uom_code": "Unknown unit."})
        attrs["uom"] = uom
        labels = [size["size_label"].strip().lower() for size in attrs["sizes"]]
        if len(set(labels)) != len(labels):
            raise serializers.ValidationError({"sizes": "Each size can only be listed once."})
        if not uom.allow_decimal and any(size["quantity"] % 1 for size in attrs["sizes"]):
            raise serializers.ValidationError({"sizes": "Quantities must be whole numbers."})
        return attrs


class ProductPhotoUploadSerializer(serializers.Serializer):
    photo = serializers.FileField()


class ProductPhotoSerializer(serializers.Serializer):
    image_url = serializers.CharField(allow_blank=True)


class CsvImportRequestSerializer(serializers.Serializer):
    csv_text = serializers.CharField()


class CsvImportRowSerializer(serializers.Serializer):
    row_number = serializers.IntegerField()
    status = serializers.ChoiceField(choices=["valid", "error"])
    row_errors = serializers.ListField(child=serializers.CharField())
    parsed = serializers.DictField()


class CsvImportPreviewResponseSerializer(serializers.Serializer):
    valid_count = serializers.IntegerField()
    error_count = serializers.IntegerField()
    rows = CsvImportRowSerializer(many=True)


class CsvImportCommitResponseSerializer(CsvImportPreviewResponseSerializer):
    imported_count = serializers.IntegerField()
    created_count = serializers.IntegerField()
    updated_count = serializers.IntegerField()
