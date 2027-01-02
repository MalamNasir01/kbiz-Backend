"""Adding products the simple way: one step for the product, its sizes and its opening stock."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils.text import slugify

from apps.accounts.models import User
from apps.audit.services import record_audit_event
from apps.business_units.models import UnitOfMeasure
from apps.catalog.models import Product, ProductVariant
from apps.inventory.models import MovementType, StockBalance
from apps.inventory.services import record_stock_movement


def _new_sku(product: Product, size_label: str) -> str:
    """A readable code nobody has to type, such as PNT-RED-GLOSS-4L."""
    words = slugify(f"{product.business_unit.receipt_prefix} {product.name} {size_label}")
    base = words.upper()[:56].strip("-")
    sku, n = base, 1
    while ProductVariant.objects.filter(sku=sku).exists():
        n += 1
        sku = f"{base}-{n}"
    return sku


@transaction.atomic
def add_size(product: Product, size: dict[str, Any], *, uom: UnitOfMeasure, actor: User) -> ProductVariant:
    retail = size["retail_price_kobo"]
    wholesale = size.get("wholesale_price_kobo")
    variant = ProductVariant.objects.create(
        product=product,
        business_unit=product.business_unit,
        sku=_new_sku(product, size["size_label"]),
        size_label=size["size_label"],
        uom=uom,
        buying_cost_kobo=size["buying_cost_kobo"],
        retail_price_kobo=retail,
        # Without a wholesale price, every quantity costs the same
        wholesale_price_kobo=retail if wholesale is None else wholesale,
        min_wholesale_qty=Decimal("1") if wholesale is None else size["min_wholesale_qty"],
        low_stock_threshold=size["low_stock_threshold"],
    )
    StockBalance.objects.create(variant=variant, business_unit=product.business_unit)
    record_audit_event(
        actor=actor,
        action="variant.created",
        entity_type="ProductVariant",
        entity_id=variant.id,
        business_unit_id=product.business_unit_id,
        after_data={
            "item": f"{product.name} {variant.size_label}".strip(),
            "sku": variant.sku,
            "buying_cost_kobo": variant.buying_cost_kobo,
            "retail_price_kobo": variant.retail_price_kobo,
            "wholesale_price_kobo": variant.wholesale_price_kobo,
        },
    )
    if size["quantity"] > 0:
        record_stock_movement(
            variant_id=variant.id,
            movement_type=MovementType.PURCHASE,
            qty_delta=size["quantity"],
            unit_cost_kobo=variant.buying_cost_kobo,
            reason="Opening stock",
            source_type="opening_stock",
            actor=actor,
        )
    return variant


@transaction.atomic
def add_product(data: dict[str, Any], *, actor: User) -> Product:
    product = Product.objects.create(
        business_unit=data["business_unit"],
        category=data["category"],
        name=data["name"],
        colour=data["colour"],
        description=data["description"],
        is_published_online=data["is_published_online"],
    )
    for size in data["sizes"]:
        add_size(product, size, uom=data["uom"], actor=actor)
    return product
