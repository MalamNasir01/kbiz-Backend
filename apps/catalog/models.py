from __future__ import annotations

import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.text import slugify

from apps.business_units.models import BusinessUnit, UnitOfMeasure


class Category(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.CASCADE, related_name="categories"
    )
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, blank=True)
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="children"
    )
    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["business_unit", "slug"],
                name="unique_category_slug_per_unit",
            )
        ]

    def __str__(self) -> str:
        return f"{self.business_unit.name} / {self.name}"

    def save(self, *args, **kwargs):
        if not self.slug:
            # "Gloss" can sit under more than one main category, but web addresses must differ
            base = slugify(self.name)[:130] or "category"
            taken = Category.objects.filter(business_unit_id=self.business_unit_id).exclude(pk=self.pk)
            self.slug, n = base, 1
            while taken.filter(slug=self.slug).exists():
                n += 1
                self.slug = f"{base}-{n}"
        return super().save(*args, **kwargs)


class Brand(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, null=True, blank=True, on_delete=models.CASCADE, related_name="brands"
    )
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["business_unit", "slug"],
                name="unique_brand_slug_per_unit",
            ),
            models.UniqueConstraint(
                fields=["slug"],
                condition=models.Q(business_unit__isnull=True),
                name="unique_global_brand_slug",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        return super().save(*args, **kwargs)


class Product(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="products"
    )
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    brand = models.ForeignKey(
        Brand, null=True, blank=True, on_delete=models.SET_NULL, related_name="products"
    )
    name = models.CharField(max_length=180)
    slug = models.SlugField(max_length=200, unique=True, blank=True)
    description = models.TextField(blank=True, default="")
    colour = models.CharField(max_length=64, blank=True, default="", db_index=True)
    image_url = models.URLField(max_length=500, blank=True, default="")
    is_published_online = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or "product"
            candidate = base
            suffix = 1
            while Product.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                suffix += 1
                candidate = f"{base}-{suffix}"
            self.slug = candidate
        return super().save(*args, **kwargs)

    def clean(self) -> None:
        if self.category_id and self.category.business_unit_id != self.business_unit_id:
            raise ValidationError({"category": "Category must belong to the same business unit."})


class ProductVariant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="variants")
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="variants"
    )
    sku = models.CharField(max_length=64, unique=True, db_index=True)
    barcode = models.CharField(max_length=64, null=True, blank=True, unique=True)
    size_label = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="Container or pack size, e.g. 1L, 4L, 20L, 1 Crate (30 eggs).",
    )
    uom = models.ForeignKey(UnitOfMeasure, on_delete=models.PROTECT, related_name="variants")
    image_url = models.URLField(max_length=500, blank=True, default="")

    # Money stored strictly as integer kobo (1 NGN = 100 kobo)
    buying_cost_kobo = models.BigIntegerField(
        default=0, help_text="Current weighted average unit cost in integer kobo."
    )
    retail_price_kobo = models.BigIntegerField(default=0)
    wholesale_price_kobo = models.BigIntegerField(default=0)
    min_wholesale_qty = models.DecimalField(
        max_digits=14, decimal_places=3, default=Decimal("1.000")
    )

    low_stock_threshold = models.DecimalField(
        max_digits=14, decimal_places=3, default=Decimal("0.000")
    )
    low_stock_alert_active = models.BooleanField(
        default=False,
        help_text="Latch preventing duplicate low-stock alerts until stock rises above threshold.",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["product__name", "size_label", "sku"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(buying_cost_kobo__gte=0),
                name="variant_buying_cost_kobo_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(retail_price_kobo__gte=0),
                name="variant_retail_price_kobo_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(wholesale_price_kobo__gte=0),
                name="variant_wholesale_price_kobo_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(min_wholesale_qty__gt=Decimal("0")),
                name="variant_min_wholesale_qty_gt_0",
            ),
            models.CheckConstraint(
                condition=models.Q(low_stock_threshold__gte=Decimal("0")),
                name="variant_low_stock_threshold_gte_0",
            ),
        ]

    def __str__(self) -> str:
        size = f" ({self.size_label})" if self.size_label else ""
        return f"{self.product.name}{size} [{self.sku}]"

    def save(self, *args, **kwargs):
        self.sku = self.sku.strip().upper()
        if self.barcode is not None:
            cleaned = self.barcode.strip()
            self.barcode = cleaned or None
        if self.product_id and not self.business_unit_id:
            self.business_unit_id = self.product.business_unit_id
        return super().save(*args, **kwargs)
