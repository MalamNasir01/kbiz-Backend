from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from apps.catalog.models import ProductVariant

PricingTier = Literal["retail", "wholesale"]


@dataclass(frozen=True)
class ResolvedPrice:
    unit_price_kobo: int
    pricing_tier: PricingTier


def resolve_unit_price(
    variant: ProductVariant,
    qty: Decimal,
    *,
    customer_is_wholesale: bool = False,
) -> ResolvedPrice:
    """
    Determine retail vs wholesale unit price in integer kobo.
    Wholesale applies when qty >= variant.min_wholesale_qty OR customer_is_wholesale is True.
    """
    if customer_is_wholesale or qty >= variant.min_wholesale_qty:
        return ResolvedPrice(
            unit_price_kobo=variant.wholesale_price_kobo,
            pricing_tier="wholesale",
        )
    return ResolvedPrice(
        unit_price_kobo=variant.retail_price_kobo,
        pricing_tier="retail",
    )


def stock_state_label(available_qty: Decimal, low_stock_threshold: Decimal) -> str:
    if available_qty <= Decimal("0"):
        return "out_of_stock"
    if low_stock_threshold > Decimal("0") and available_qty <= low_stock_threshold:
        return "low_stock"
    return "in_stock"
