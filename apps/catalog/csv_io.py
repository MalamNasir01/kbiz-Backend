from __future__ import annotations

import csv
import io
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from django.db import transaction

from apps.accounts.models import User
from apps.accounts.permissions import accessible_unit_ids
from apps.business_units.models import BusinessUnit, UnitOfMeasure
from apps.catalog.models import Brand, Category, Product, ProductVariant
from apps.inventory.models import StockBalance

CSV_COLUMNS = [
    "business_unit_slug",
    "category_name",
    "brand_name",
    "product_name",
    "colour",
    "sku",
    "barcode",
    "size_label",
    "uom_code",
    "buying_cost_kobo",
    "retail_price_kobo",
    "wholesale_price_kobo",
    "min_wholesale_qty",
    "low_stock_threshold",
    "is_published_online",
]


def export_catalog_csv(user: User, business_unit_id: UUID | None = None) -> str:
    allowed = accessible_unit_ids(user)
    qs = ProductVariant.objects.select_related(
        "product", "product__category", "product__brand", "business_unit", "uom"
    ).filter(business_unit_id__in=allowed)
    if business_unit_id:
        qs = qs.filter(business_unit_id=business_unit_id)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CSV_COLUMNS)
    for v in qs.order_by("business_unit__name", "product__name", "sku"):
        writer.writerow(
            [
                v.business_unit.slug,
                v.product.category.name,
                v.product.brand.name if v.product.brand else "",
                v.product.name,
                v.product.colour,
                v.sku,
                v.barcode or "",
                v.size_label,
                v.uom.code,
                v.buying_cost_kobo,
                v.retail_price_kobo,
                v.wholesale_price_kobo,
                str(v.min_wholesale_qty),
                str(v.low_stock_threshold),
                "true" if v.product.is_published_online else "false",
            ]
        )
    return buf.getvalue()


def _parse_non_negative_int(raw: str, field: str, errors: list[str]) -> int:
    try:
        val = int(raw.strip())
        if val < 0:
            errors.append(f"{field} must be >= 0.")
            return 0
        return val
    except (ValueError, AttributeError):
        errors.append(f"{field} must be an integer kobo value.")
        return 0


def _parse_decimal(raw: str, field: str, errors: list[str], *, positive: bool = False) -> Decimal:
    try:
        val = Decimal(raw.strip())
        if positive and val <= 0:
            errors.append(f"{field} must be > 0.")
        elif not positive and val < 0:
            errors.append(f"{field} must be >= 0.")
        return val
    except (InvalidOperation, AttributeError):
        errors.append(f"{field} must be a valid decimal number.")
        return Decimal("0")


def preview_catalog_csv(csv_text: str, user: User) -> dict[str, Any]:
    allowed_units = {
        u.slug: u for u in BusinessUnit.objects.filter(id__in=accessible_unit_ids(user))
    }
    uoms_by_code = {u.code: u for u in UnitOfMeasure.objects.filter(is_active=True)}

    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    if not reader.fieldnames:
        return {"valid_count": 0, "error_count": 1, "rows": [{"row_number": 1, "status": "error", "row_errors": ["CSV file is empty or missing headers."], "parsed": {}}]}

    required = {"business_unit_slug", "category_name", "product_name", "sku", "uom_code", "retail_price_kobo", "wholesale_price_kobo"}
    missing_headers = sorted(required - set(reader.fieldnames))
    if missing_headers:
        return {
            "valid_count": 0,
            "error_count": 1,
            "rows": [
                {
                    "row_number": 1,
                    "status": "error",
                    "row_errors": [f"Missing required column(s): {', '.join(missing_headers)}"],
                    "parsed": {},
                }
            ],
        }

    rows: list[dict[str, Any]] = []
    seen_skus: set[str] = set()
    valid_count = 0
    error_count = 0

    for idx, raw_row in enumerate(reader, start=2):
        errors: list[str] = []
        unit_slug = (raw_row.get("business_unit_slug") or "").strip()
        category_name = (raw_row.get("category_name") or "").strip()
        brand_name = (raw_row.get("brand_name") or "").strip()
        product_name = (raw_row.get("product_name") or "").strip()
        colour = (raw_row.get("colour") or "").strip()
        sku = (raw_row.get("sku") or "").strip().upper()
        barcode = (raw_row.get("barcode") or "").strip()
        size_label = (raw_row.get("size_label") or "").strip()
        uom_code = (raw_row.get("uom_code") or "").strip()

        if unit_slug not in allowed_units:
            errors.append(f"Unknown or inaccessible business_unit_slug '{unit_slug}'.")
        if not category_name:
            errors.append("category_name is required.")
        if not product_name:
            errors.append("product_name is required.")
        if not sku:
            errors.append("sku is required.")
        elif sku in seen_skus:
            errors.append(f"Duplicate SKU '{sku}' in CSV.")
        else:
            seen_skus.add(sku)

        if uom_code not in uoms_by_code:
            errors.append(f"Unknown uom_code '{uom_code}'.")

        buying_cost_kobo = _parse_non_negative_int(raw_row.get("buying_cost_kobo") or "0", "buying_cost_kobo", errors)
        retail_price_kobo = _parse_non_negative_int(raw_row.get("retail_price_kobo") or "", "retail_price_kobo", errors)
        wholesale_price_kobo = _parse_non_negative_int(raw_row.get("wholesale_price_kobo") or "", "wholesale_price_kobo", errors)
        min_wholesale_qty = _parse_decimal(raw_row.get("min_wholesale_qty") or "1", "min_wholesale_qty", errors, positive=True)
        low_stock_threshold = _parse_decimal(raw_row.get("low_stock_threshold") or "0", "low_stock_threshold", errors)
        is_published = (raw_row.get("is_published_online") or "true").strip().lower() in {"true", "1", "yes"}

        status = "valid" if not errors else "error"
        if status == "valid":
            valid_count += 1
        else:
            error_count += 1

        rows.append(
            {
                "row_number": idx,
                "status": status,
                "row_errors": errors,
                "parsed": {
                    "business_unit_slug": unit_slug,
                    "category_name": category_name,
                    "brand_name": brand_name,
                    "product_name": product_name,
                    "colour": colour,
                    "sku": sku,
                    "barcode": barcode,
                    "size_label": size_label,
                    "uom_code": uom_code,
                    "buying_cost_kobo": buying_cost_kobo,
                    "retail_price_kobo": retail_price_kobo,
                    "wholesale_price_kobo": wholesale_price_kobo,
                    "min_wholesale_qty": str(min_wholesale_qty),
                    "low_stock_threshold": str(low_stock_threshold),
                    "is_published_online": is_published,
                },
            }
        )

    return {"valid_count": valid_count, "error_count": error_count, "rows": rows}


def commit_catalog_csv(csv_text: str, user: User) -> dict[str, Any]:
    preview = preview_catalog_csv(csv_text, user)
    if preview["error_count"] > 0:
        return {"imported_count": 0, "created_count": 0, "updated_count": 0, **preview}

    units_by_slug = {
        u.slug: u for u in BusinessUnit.objects.filter(id__in=accessible_unit_ids(user))
    }
    uoms_by_code = {u.code: u for u in UnitOfMeasure.objects.filter(is_active=True)}

    created_count = 0
    updated_count = 0
    with transaction.atomic():
        for row in preview["rows"]:
            p = row["parsed"]
            unit = units_by_slug[p["business_unit_slug"]]
            # The same name can now be used under two main categories, so take the first
            category = Category.objects.filter(
                business_unit=unit, name=p["category_name"]
            ).first() or Category.objects.create(business_unit=unit, name=p["category_name"])
            brand = None
            if p["brand_name"]:
                brand, _ = Brand.objects.get_or_create(
                    business_unit=unit,
                    name=p["brand_name"],
                )
            product, _ = Product.objects.get_or_create(
                business_unit=unit,
                name=p["product_name"],
                defaults={
                    "category": category,
                    "brand": brand,
                    "colour": p["colour"],
                    "is_published_online": p["is_published_online"],
                },
            )
            uom = uoms_by_code[p["uom_code"]]
            variant, created = ProductVariant.objects.update_or_create(
                sku=p["sku"],
                defaults={
                    "product": product,
                    "business_unit": unit,
                    "barcode": p["barcode"] or None,
                    "size_label": p["size_label"],
                    "uom": uom,
                    "buying_cost_kobo": p["buying_cost_kobo"],
                    "retail_price_kobo": p["retail_price_kobo"],
                    "wholesale_price_kobo": p["wholesale_price_kobo"],
                    "min_wholesale_qty": Decimal(p["min_wholesale_qty"]),
                    "low_stock_threshold": Decimal(p["low_stock_threshold"]),
                },
            )
            StockBalance.objects.get_or_create(
                variant=variant, defaults={"business_unit": unit}
            )
            if created:
                created_count += 1
            else:
                updated_count += 1

    return {
        "imported_count": created_count + updated_count,
        "created_count": created_count,
        "updated_count": updated_count,
        "valid_count": preview["valid_count"],
        "error_count": 0,
        "rows": preview["rows"],
    }
