from __future__ import annotations

import builtins
from decimal import Decimal

import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.business_units.models import BusinessUnit
from apps.catalog.models import Category, Product, ProductVariant
from apps.inventory.models import StockMovement

pytestmark = pytest.mark.django_db


@pytest.fixture
def shop():
    call_command("seed_business_units")
    return BusinessUnit.objects.get(slug="paint-shop")


@pytest.fixture
def owner(shop):
    client = APIClient()
    client.force_authenticate(User.objects.create_owner("owner-add@kwargana.test", "StrongPass!2026"))
    return client


def _staff(role: str, unit: BusinessUnit) -> APIClient:
    user = User.objects.create_user(f"{role}-add@kwargana.test", "StrongPass!2026", full_name="S", role=role)
    UserBusinessUnitMembership.objects.create(user=user, business_unit=unit)
    client = APIClient()
    client.force_authenticate(user)
    return client


def _paint(shop, category, **changes):
    return {
        "business_unit": str(shop.id),
        "category": str(category.id),
        "name": "Red Gloss",
        "colour": "Signal Red",
        "sizes": [
            {"size_label": "4L", "quantity": "12", "retail_price_kobo": 800_000, "buying_cost_kobo": 600_000},
            {
                "size_label": "20L",
                "quantity": "0",
                "retail_price_kobo": 3_600_000,
                "wholesale_price_kobo": 3_300_000,
                "min_wholesale_qty": "5",
            },
        ],
        **changes,
    }


def test_paint_is_added_with_sizes_prices_and_stock(shop, owner):
    category = Category.objects.create(business_unit=shop, name="Gloss")
    res = owner.post("/api/v1/products/quick-add/", _paint(shop, category), format="json")
    assert res.status_code == 201, res.content
    four, twenty = sorted(res.json()["variants"], key=lambda v: v["retail_price_kobo"])
    assert four["sku"] == "PNT-RED-GLOSS-4L"
    assert Decimal(four["available_qty"]) == 12
    assert four["wholesale_price_kobo"] == 800_000  # Same price for any quantity
    assert (twenty["wholesale_price_kobo"], Decimal(twenty["min_wholesale_qty"])) == (3_300_000, 5)
    assert StockMovement.objects.get().reason == "Opening stock"
    assert owner.post("/api/v1/inventory/reconcile/").json()["is_reconciled"] is True
    # A second paint with the same name still gets its own codes
    again = owner.post("/api/v1/products/quick-add/", _paint(shop, category), format="json").json()
    assert {v["sku"] for v in again["variants"]} == {"PNT-RED-GLOSS-4L-2", "PNT-RED-GLOSS-20L-2"}


@pytest.mark.parametrize(
    "sizes",
    [
        [],
        [{"size_label": "4L", "retail_price_kobo": 0}],
        [{"size_label": "4L", "retail_price_kobo": 100, "quantity": "1.5"}],
        [{"size_label": "4L", "retail_price_kobo": 100}, {"size_label": "4l", "retail_price_kobo": 100}],
    ],
)
def test_nothing_is_saved_when_a_size_is_wrong(shop, owner, sizes):
    category = Category.objects.create(business_unit=shop, name="Gloss")
    res = owner.post("/api/v1/products/quick-add/", _paint(shop, category, sizes=sizes), format="json")
    assert res.status_code == 400
    assert not Product.objects.exists()


def test_only_the_shops_own_managers_can_add(shop):
    category = Category.objects.create(business_unit=shop, name="Gloss")
    poultry = BusinessUnit.objects.get(slug="poultry")
    assert _staff(UserRole.CASHIER, shop).post(
        "/api/v1/products/quick-add/", _paint(shop, category), format="json"
    ).status_code == 403
    manager = _staff(UserRole.MANAGER, poultry)
    assert manager.post(
        "/api/v1/products/quick-add/", _paint(shop, category), format="json"
    ).status_code == 403
    assert not Product.objects.exists()


def test_add_a_size_then_restock_averages_the_cost(shop, owner):
    category = Category.objects.create(business_unit=shop, name="Gloss")
    product = owner.post("/api/v1/products/quick-add/", _paint(shop, category), format="json").json()
    url = f"/api/v1/products/{product['id']}/sizes/"
    body = {"size_label": "1L", "quantity": "10", "retail_price_kobo": 250_000, "buying_cost_kobo": 100_000}
    assert owner.post(url, body, format="json").status_code == 201
    assert owner.post(url, body, format="json").status_code == 400
    variant = ProductVariant.objects.get(size_label="1L")
    res = owner.post(
        "/api/v1/inventory/restock/",
        {"variant": str(variant.id), "quantity": "10", "unit_cost_kobo": 200_000},
        format="json",
    )
    assert res.status_code == 201
    variant.refresh_from_db()
    assert variant.buying_cost_kobo == 150_000
    assert variant.stock_balance.on_hand_qty == 20
    bad = {"variant": str(variant.id), "quantity": "-5"}
    assert owner.post("/api/v1/inventory/restock/", bad, format="json").status_code == 400


def test_sub_categories(shop, owner):
    def add(name, parent=None, unit=shop):
        return owner.post(
            "/api/v1/categories/",
            {"business_unit": str(unit.id), "name": name, "parent": parent},
            format="json",
        )

    inside, outside = add("Interior").json()["id"], add("Exterior").json()["id"]
    gloss = add("Gloss", inside)
    assert gloss.status_code == 201
    assert add("Gloss", outside).status_code == 201  # The same name under another main category
    assert add("gloss", inside).status_code == 400
    assert add("Deep", gloss.json()["id"]).status_code == 400
    assert add("Eggs", inside, BusinessUnit.objects.get(slug="poultry")).status_code == 400
    assert owner.delete(f"/api/v1/categories/{inside}/").status_code == 400
    assert owner.delete(f"/api/v1/categories/{gloss.json()['id']}/").status_code == 204


def test_missing_pdf_library_gives_a_clear_message(owner, monkeypatch):
    real = builtins.__import__

    def no_pango(name, *args, **kwargs):
        if name == "weasyprint":
            raise OSError("cannot load library 'libpango-1.0-0'")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pango)
    res = owner.get("/api/v1/reports/sales/?export=pdf")
    assert res.status_code == 503
    assert "Pango" in str(res.json())
