from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.business_units.models import BusinessUnit, UnitOfMeasure
from apps.catalog.models import Category, Product, ProductVariant
from apps.inventory.models import MovementType, StockBalance
from apps.inventory.services import reconcile_stock, record_stock_movement


@pytest.mark.django_db
def test_poultry_feed_eggs_mortality_and_stock_ledger():
    call_command("seed_business_units")
    poultry = BusinessUnit.objects.get(slug="poultry")
    kg = UnitOfMeasure.objects.get(code="kg")
    crate = UnitOfMeasure.objects.get(code="crate")

    cat = Category.objects.create(business_unit=poultry, name="Poultry")
    feed_prod = Product.objects.create(
        business_unit=poultry, category=cat, name="Layer Mash", is_published_online=False
    )
    feed_v = ProductVariant.objects.create(
        product=feed_prod,
        business_unit=poultry,
        sku="FEED-LM-KG",
        size_label="kg",
        uom=kg,
        buying_cost_kobo=100_000,  # ₦1,000/kg
        retail_price_kobo=0,
        wholesale_price_kobo=0,
    )
    StockBalance.objects.create(variant=feed_v, business_unit=poultry)
    record_stock_movement(
        variant_id=feed_v.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("100.000"),
        unit_cost_kobo=100_000,
        update_wac=True,
    )

    egg_prod = Product.objects.create(
        business_unit=poultry, category=cat, name="Fresh Crate Eggs", is_published_online=True
    )
    egg_v = ProductVariant.objects.create(
        product=egg_prod,
        business_unit=poultry,
        sku="EGG-CRT",
        size_label="Crate",
        uom=crate,
        buying_cost_kobo=0,
        retail_price_kobo=450_000,
        wholesale_price_kobo=420_000,
        min_wholesale_qty=Decimal("10"),
    )
    StockBalance.objects.create(variant=egg_v, business_unit=poultry)

    owner = User.objects.create_owner("owner-farm@kwargana.test", "StrongPass!2026")
    farm_staff = User.objects.create_user(
        "farm@kwargana.test", "StrongPass!2026", full_name="Farm Hand", role=UserRole.FARM_STAFF
    )
    cashier = User.objects.create_user(
        "cashier-farm@kwargana.test", "StrongPass!2026", full_name="Cashier", role=UserRole.CASHIER
    )
    UserBusinessUnitMembership.objects.create(user=farm_staff, business_unit=poultry)
    UserBusinessUnitMembership.objects.create(user=cashier, business_unit=poultry)

    # Cashier is denied poultry endpoints
    c_client = APIClient()
    c_client.force_authenticate(user=cashier)
    assert c_client.get("/api/v1/poultry/batches/").status_code == 403

    o_client = APIClient()
    o_client.force_authenticate(user=owner)
    batch_resp = o_client.post(
        "/api/v1/poultry/batches/",
        {
            "business_unit": str(poultry.id),
            "bird_type": "Layers",
            "source": "Zartech Hatchery",
            "arrival_date": "2026-10-01",
            "starting_count": 500,
            "acquisition_cost_kobo": 50_000_000,
            "house": "Pen A",
            "egg_variant": str(egg_v.id),
        },
        format="json",
    )
    assert batch_resp.status_code == 201
    batch_id = batch_resp.json()["id"]

    # Farm staff logs daily record: 5 deaths, 25.5kg feed used, 10 crates good eggs, 1 broken
    f_client = APIClient()
    f_client.force_authenticate(user=farm_staff)
    log_resp = f_client.post(
        f"/api/v1/poultry/batches/{batch_id}/daily-records/",
        {
            "record_date": str(date(2026, 12, 31)),
            "deaths_count": 5,
            "death_cause": "Heat stress",
            "feed_variant": str(feed_v.id),
            "feed_qty_used": "25.500",
            "egg_variant": str(egg_v.id),
            "good_eggs_qty": "10.000",
            "broken_eggs_qty": "1.000",
            "medication_note": "Vitamins",
            "medication_cost_kobo": 0,
        },
        format="json",
    )
    assert log_resp.status_code == 201

    # Feed deducted 100 -> 74.5 kg; good eggs added 0 -> 10 crates with WAC = (25.5 * 100,000)/10 = 255,000 kobo/crate
    assert StockBalance.objects.get(variant=feed_v).on_hand_qty == Decimal("74.500")
    assert StockBalance.objects.get(variant=egg_v).on_hand_qty == Decimal("10.000")
    egg_v.refresh_from_db()
    assert egg_v.buying_cost_kobo == 255_000

    # Bird sale event reduces live bird count: 500 - 5 deaths - 15 sold = 480
    ev = o_client.post(
        f"/api/v1/poultry/batches/{batch_id}/bird-events/",
        {
            "event_type": "sale",
            "count": 15,
            "revenue_kobo": 9_000_000,
            "reason": "Culled birds sold",
            "event_date": "2026-12-31",
        },
        format="json",
    )
    assert ev.status_code == 201

    # Farm staff summary omits cost & profit; owner summary includes them
    fs_summary = f_client.get(f"/api/v1/poultry/batches/{batch_id}/summary/").json()
    assert fs_summary["live_bird_count"] == 480
    assert fs_summary["mortality_rate_pct"] == 1.0
    assert "total_cost_kobo" not in fs_summary

    owner_summary = o_client.get(f"/api/v1/poultry/batches/{batch_id}/summary/").json()
    assert owner_summary["total_cost_kobo"] == 52_550_000
    assert owner_summary["total_revenue_kobo"] == 9_000_000
    assert reconcile_stock()["is_reconciled"] is True


@pytest.mark.django_db
def test_crop_inputs_costs_and_harvest_capitalize_into_stock_wac():
    call_command("seed_business_units")
    crops = BusinessUnit.objects.get(slug="crop-farm")
    kg = UnitOfMeasure.objects.get(code="kg")
    bag = UnitOfMeasure.objects.get(code="bag")
    cat = Category.objects.create(business_unit=crops, name="Farm Produce")

    fert_prod = Product.objects.create(
        business_unit=crops, category=cat, name="NPK Fertilizer", is_published_online=False
    )
    fert_v = ProductVariant.objects.create(
        product=fert_prod,
        business_unit=crops,
        sku="FERT-NPK",
        size_label="kg",
        uom=kg,
        buying_cost_kobo=80_000,  # ₦800/kg
    )
    StockBalance.objects.create(variant=fert_v, business_unit=crops)
    record_stock_movement(
        variant_id=fert_v.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("50"),
        unit_cost_kobo=80_000,
        update_wac=True,
    )

    maize_prod = Product.objects.create(
        business_unit=crops, category=cat, name="Dry Maize", is_published_online=True
    )
    maize_v = ProductVariant.objects.create(
        product=maize_prod,
        business_unit=crops,
        sku="MAIZE-100KG",
        size_label="100kg Bag",
        uom=bag,
        buying_cost_kobo=0,
        retail_price_kobo=4_500_000,
        wholesale_price_kobo=4_200_000,
    )
    StockBalance.objects.create(variant=maize_v, business_unit=crops)

    owner = User.objects.create_owner("owner-crop@kwargana.test", "StrongPass!2026")
    client = APIClient()
    client.force_authenticate(user=owner)

    field = client.post(
        "/api/v1/crops/fields/",
        {"business_unit": str(crops.id), "name": "North Plot", "area_value": "2.000", "area_unit": "hectare"},
        format="json",
    ).json()

    cycle = client.post(
        "/api/v1/crops/cycles/",
        {
            "business_unit": str(crops.id),
            "field": field["id"],
            "crop_name": "Yellow Maize",
            "area_planted": "2.000",
            "planting_date": "2026-06-01",
            "expected_harvest_date": "2026-10-15",
        },
        format="json",
    ).json()
    cycle_id = cycle["id"]

    # Apply 10kg fertilizer (cost = 800,000 kobo) -> stock drops 50 -> 40
    assert (
        client.post(
            f"/api/v1/crops/cycles/{cycle_id}/inputs/",
            {"variant": str(fert_v.id), "qty_used": "10.000", "usage_date": "2026-06-15"},
            format="json",
        ).status_code
        == 201
    )
    assert StockBalance.objects.get(variant=fert_v).on_hand_qty == Decimal("40.000")

    # Record ₦12,000 (1,200,000 kobo) labour -> total WIP = 2,000,000 kobo
    assert (
        client.post(
            f"/api/v1/crops/cycles/{cycle_id}/costs/",
            {
                "cost_type": "labour",
                "description": "Weeding crew",
                "amount_kobo": 1_200_000,
                "cost_date": "2026-07-01",
            },
            format="json",
        ).status_code
        == 201
    )

    # Harvest 20 bags (2 lost) -> stock increases 0 -> 20, WAC = 2,000,000 / 20 = 100,000 kobo/bag!
    assert (
        client.post(
            f"/api/v1/crops/cycles/{cycle_id}/harvests/",
            {
                "harvest_variant": str(maize_v.id),
                "harvested_qty": "20.000",
                "loss_qty": "2.000",
                "harvest_date": "2026-10-12",
            },
            format="json",
        ).status_code
        == 201
    )
    assert StockBalance.objects.get(variant=maize_v).on_hand_qty == Decimal("20.000")
    maize_v.refresh_from_db()
    assert maize_v.buying_cost_kobo == 100_000

    summary = client.get(f"/api/v1/crops/cycles/{cycle_id}/summary/").json()
    assert summary["yield_per_area"] == 10.0
    assert summary["total_cost_kobo"] == 2_000_000
    assert reconcile_stock()["is_reconciled"] is True
