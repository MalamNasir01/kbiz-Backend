from __future__ import annotations

import threading
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, close_old_connections, connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.business_units.models import BusinessUnit, UnitOfMeasure
from apps.catalog.models import Category, Product, ProductVariant
from apps.catalog.pricing import resolve_unit_price
from apps.inventory.models import LowStockAlert, MovementType, StockBalance
from apps.inventory.services import (
    InsufficientStockError,
    ReservationLineInput,
    convert_uom_quantity,
    deduct_reservations_for_sale,
    reconcile_stock,
    record_stock_movement,
    release_reservations_for_sale,
    reserve_stock_lines,
)
from apps.purchasing.models import Supplier


def _seed_paint_variant(
    *,
    sku: str = "PNT-WHT-4L",
    uom_code: str = "tin",
    buying_cost_kobo: int = 400_000,
    retail_price_kobo: int = 600_000,
    wholesale_price_kobo: int = 520_000,
    min_wholesale_qty: Decimal = Decimal("5.000"),
    low_stock_threshold: Decimal = Decimal("3.000"),
) -> tuple[BusinessUnit, ProductVariant]:
    call_command("seed_business_units")
    unit = BusinessUnit.objects.get(slug="paint-shop")
    cat, _ = Category.objects.get_or_create(business_unit=unit, name="Emulsion Paint")
    uom = UnitOfMeasure.objects.get(code=uom_code)
    prod, _ = Product.objects.get_or_create(
        business_unit=unit,
        category=cat,
        name="Kwargana Satin Emulsion",
        defaults={"colour": "Pure White"},
    )
    variant = ProductVariant.objects.create(
        product=prod,
        business_unit=unit,
        sku=sku,
        size_label="4L",
        uom=uom,
        buying_cost_kobo=buying_cost_kobo,
        retail_price_kobo=retail_price_kobo,
        wholesale_price_kobo=wholesale_price_kobo,
        min_wholesale_qty=min_wholesale_qty,
        low_stock_threshold=low_stock_threshold,
    )
    StockBalance.objects.create(variant=variant, business_unit=unit)
    return unit, variant


@pytest.mark.django_db
def test_wholesale_pricing_boundaries_and_wholesale_customer():
    _, variant = _seed_paint_variant(min_wholesale_qty=Decimal("5.000"))

    # One below minimum -> retail
    below = resolve_unit_price(variant, Decimal("4"))
    assert below.pricing_tier == "retail"
    assert below.unit_price_kobo == 600_000

    # Exactly at minimum -> wholesale
    exact = resolve_unit_price(variant, Decimal("5"))
    assert exact.pricing_tier == "wholesale"
    assert exact.unit_price_kobo == 520_000

    # One above minimum -> wholesale
    above = resolve_unit_price(variant, Decimal("6"))
    assert above.pricing_tier == "wholesale"
    assert above.unit_price_kobo == 520_000

    # Wholesale-flagged customer gets wholesale even at qty 1
    vip = resolve_unit_price(variant, Decimal("1"), customer_is_wholesale=True)
    assert vip.pricing_tier == "wholesale"
    assert vip.unit_price_kobo == 520_000


@pytest.mark.django_db
def test_purchase_receive_updates_stock_and_weighted_average_cost():
    unit, variant = _seed_paint_variant(buying_cost_kobo=0)
    owner = User.objects.create_owner("owner-po@kwargana.test", "StrongPass!2026")
    supplier = Supplier.objects.create(
        business_unit=unit, name="Lagos Coatings Ltd", phone_e164="08031234567"
    )
    client = APIClient()
    client.force_authenticate(user=owner)

    # First purchase: 10 tins @ ₦1,000 (100,000 kobo)
    p1 = client.post(
        "/api/v1/purchases/",
        {
            "business_unit": str(unit.id),
            "supplier": str(supplier.id),
            "lines": [{"variant": str(variant.id), "qty": "10.000", "unit_cost_kobo": 100_000}],
        },
        format="json",
    )
    assert p1.status_code == 201
    p1_id = p1.json()["id"]
    assert p1.json()["total_cost_kobo"] == 1_000_000

    r1 = client.post(f"/api/v1/purchases/{p1_id}/receive/")
    assert r1.status_code == 200
    assert r1.json()["status"] == "received"

    # Double-receive must be rejected
    assert client.post(f"/api/v1/purchases/{p1_id}/receive/").status_code == 400

    variant.refresh_from_db()
    bal = StockBalance.objects.get(variant=variant)
    assert bal.on_hand_qty == Decimal("10.000")
    assert variant.buying_cost_kobo == 100_000

    # Second purchase: 10 tins @ ₦1,500 (150,000 kobo) -> WAC = ₦1,250 (125,000 kobo)
    p2 = client.post(
        "/api/v1/purchases/",
        {
            "business_unit": str(unit.id),
            "supplier": str(supplier.id),
            "lines": [{"variant": str(variant.id), "qty": "10.000", "unit_cost_kobo": 150_000}],
        },
        format="json",
    )
    assert client.post(f"/api/v1/purchases/{p2.json()['id']}/receive/").status_code == 200

    variant.refresh_from_db()
    bal.refresh_from_db()
    assert bal.on_hand_qty == Decimal("20.000")
    assert variant.buying_cost_kobo == 125_000

    rec = reconcile_stock(unit.id)
    assert rec["is_reconciled"] is True
    assert rec["discrepancy_count"] == 0


@pytest.mark.django_db
def test_stock_movement_immutability_and_uom_conversions():
    unit, variant = _seed_paint_variant(uom_code="kg")
    mv = record_stock_movement(
        variant_id=variant.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("12.500"),
        unit_cost_kobo=50_000,
        reason="Decimal feed purchase",
        update_wac=True,
    )
    assert StockBalance.objects.get(variant=variant).on_hand_qty == Decimal("12.500")

    # ORM blocks updates and deletes
    with pytest.raises(PermissionError):
        mv.reason = "tampered"
        mv.save()
    with pytest.raises(PermissionError):
        mv.delete()

    # PostgreSQL trigger blocks raw SQL update/delete
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE inventory_stockmovement SET qty_delta = 99 WHERE id = %s", [mv.id])
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("DELETE FROM inventory_stockmovement WHERE id = %s", [mv.id])

    # Discrete unit rejects decimals
    _, tin_variant = _seed_paint_variant(sku="PNT-TIN-1L", uom_code="tin")
    with pytest.raises(ValidationError):
        record_stock_movement(
            variant_id=tin_variant.id,
            movement_type=MovementType.PURCHASE,
            qty_delta=Decimal("1.500"),
            unit_cost_kobo=10_000,
        )

    # UOM conversion: 90 eggs = 3 crates, 2.5 crates = 75 eggs
    egg = UnitOfMeasure.objects.get(code="egg")
    crate = UnitOfMeasure.objects.get(code="crate")
    kg = UnitOfMeasure.objects.get(code="kg")
    assert convert_uom_quantity(Decimal("90"), egg, crate) == Decimal("3.000")
    assert convert_uom_quantity(Decimal("2.5"), crate, egg) == Decimal("75.000")
    with pytest.raises(ValidationError):
        convert_uom_quantity(Decimal("10"), kg, crate)


@pytest.mark.django_db
def test_low_stock_alert_fires_once_per_drop_and_resets_on_restock():
    unit, variant = _seed_paint_variant(low_stock_threshold=Decimal("3.000"))
    poultry = BusinessUnit.objects.get(slug="poultry")
    User.objects.create_owner("owner-alert@kwargana.test", "StrongPass!2026")
    paint_mgr = User.objects.create_user(
        "paint-mgr@kwargana.test", "StrongPass!2026", full_name="Paint Mgr", role=UserRole.MANAGER
    )
    poultry_mgr = User.objects.create_user(
        "poultry-mgr@kwargana.test", "StrongPass!2026", full_name="Poultry Mgr", role=UserRole.MANAGER
    )
    UserBusinessUnitMembership.objects.create(user=paint_mgr, business_unit=unit)
    UserBusinessUnitMembership.objects.create(user=poultry_mgr, business_unit=poultry)

    record_stock_movement(
        variant_id=variant.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("10"),
        unit_cost_kobo=100_000,
    )
    mail.outbox.clear()

    # Drop from 10 -> 3 (hits threshold): fires 1 alert to Owner + Paint Manager only
    record_stock_movement(
        variant_id=variant.id, movement_type=MovementType.SALE, qty_delta=Decimal("-7")
    )
    assert LowStockAlert.objects.filter(variant=variant).count() == 1
    assert len(mail.outbox) == 1
    assert set(mail.outbox[0].to) == {"owner-alert@kwargana.test", "paint-mgr@kwargana.test"}

    # Drop from 3 -> 2 (still low): NO duplicate alert
    record_stock_movement(
        variant_id=variant.id, movement_type=MovementType.SALE, qty_delta=Decimal("-1")
    )
    assert LowStockAlert.objects.filter(variant=variant).count() == 1
    assert len(mail.outbox) == 1

    # Restock 2 -> 6 (strictly above threshold): resets latch
    record_stock_movement(
        variant_id=variant.id, movement_type=MovementType.PURCHASE, qty_delta=Decimal("4")
    )
    variant.refresh_from_db()
    assert variant.low_stock_alert_active is False

    # Drop again 6 -> 2: fires 2nd alert
    record_stock_movement(
        variant_id=variant.id, movement_type=MovementType.SALE, qty_delta=Decimal("-4")
    )
    assert LowStockAlert.objects.filter(variant=variant).count() == 2


@pytest.mark.django_db(transaction=True)
def test_concurrent_reservation_on_last_item_only_one_succeeds():
    _, variant = _seed_paint_variant(sku="PNT-LAST-ITEM")
    record_stock_movement(
        variant_id=variant.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("1"),
        unit_cost_kobo=100_000,
    )

    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def try_reserve():
        close_old_connections()
        barrier.wait()
        try:
            reserve_stock_lines(
                [ReservationLineInput(sale_line_id=uuid.uuid4(), variant_id=variant.id, qty=Decimal("1"))],
                sale_id=uuid.uuid4(),
                expires_at=timezone.now() + timedelta(hours=24),
            )
            outcome = "ok"
        except InsufficientStockError:
            outcome = "insufficient"
        finally:
            connection.close()
        with lock:
            results.append(outcome)

    t1 = threading.Thread(target=try_reserve)
    t2 = threading.Thread(target=try_reserve)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert sorted(results) == ["insufficient", "ok"]
    bal = StockBalance.objects.get(variant=variant)
    assert bal.on_hand_qty == Decimal("1.000")
    assert bal.reserved_qty == Decimal("1.000")
    assert bal.available_qty == Decimal("0.000")


@pytest.mark.django_db
def test_reservation_release_exact_once_and_pack_deduction():
    _, variant = _seed_paint_variant(sku="PNT-RES-TEST")
    record_stock_movement(
        variant_id=variant.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("5"),
        unit_cost_kobo=100_000,
    )
    sale1 = uuid.uuid4()
    reserve_stock_lines(
        [ReservationLineInput(sale_line_id=uuid.uuid4(), variant_id=variant.id, qty=Decimal("2"))],
        sale_id=sale1,
        expires_at=timezone.now() + timedelta(hours=24),
    )
    # Releasing twice must only release once
    assert release_reservations_for_sale(sale1) == 1
    assert release_reservations_for_sale(sale1) == 0
    bal = StockBalance.objects.get(variant=variant)
    assert bal.reserved_qty == Decimal("0.000")
    assert bal.available_qty == Decimal("5.000")

    # Reserve and pack (deduct)
    sale2 = uuid.uuid4()
    reserve_stock_lines(
        [ReservationLineInput(sale_line_id=uuid.uuid4(), variant_id=variant.id, qty=Decimal("3"))],
        sale_id=sale2,
        expires_at=timezone.now() + timedelta(hours=24),
    )
    mvs = deduct_reservations_for_sale(sale2)
    assert len(mvs) == 1
    bal.refresh_from_db()
    assert bal.on_hand_qty == Decimal("2.000")
    assert bal.reserved_qty == Decimal("0.000")
    assert reconcile_stock()["is_reconciled"] is True


@pytest.mark.django_db
def test_cashier_cannot_read_costs_or_other_unit_and_csv_import_export():
    unit, variant = _seed_paint_variant(sku="PNT-CSV-4L")
    poultry = BusinessUnit.objects.get(slug="poultry")
    owner = User.objects.create_owner("owner-csv@kwargana.test", "StrongPass!2026")
    cashier = User.objects.create_user(
        "cashier-inv@kwargana.test", "StrongPass!2026", full_name="Cashier", role=UserRole.CASHIER
    )
    UserBusinessUnitMembership.objects.create(user=cashier, business_unit=unit)

    record_stock_movement(
        variant_id=variant.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("5"),
        unit_cost_kobo=400_000,
    )

    # Cashier API responses must physically exclude buying_cost_kobo, unit_cost_kobo, stock_value_kobo
    c_client = APIClient()
    c_client.force_authenticate(user=cashier)
    for url in [
        "/api/v1/products/",
        "/api/v1/variants/",
        "/api/v1/inventory/balances/",
        "/api/v1/inventory/movements/",
    ]:
        resp = c_client.get(url)
        assert resp.status_code == 200
        body = str(resp.json())
        assert "buying_cost_kobo" not in body
        assert "unit_cost_kobo" not in body
        assert "stock_value_kobo" not in body

    assert c_client.get("/api/v1/purchases/").status_code == 403
    assert c_client.get("/api/v1/suppliers/").status_code == 403

    # Owner CSV preview catches errors without mutating DB, then valid CSV commits cleanly
    o_client = APIClient()
    o_client.force_authenticate(user=owner)
    bad_csv = (
        "business_unit_slug,category_name,brand_name,product_name,colour,sku,barcode,size_label,"
        "uom_code,buying_cost_kobo,retail_price_kobo,wholesale_price_kobo,min_wholesale_qty,low_stock_threshold,is_published_online\n"
        "unknown-unit,Emulsion,,Gloss Paint,Blue,PNT-BLU-1L,,1L,tin,-5,300000,250000,5,2,true\n"
    )
    prev = o_client.post("/api/v1/catalog/import/preview/", {"csv_text": bad_csv}, format="json")
    assert prev.status_code == 200
    assert prev.json()["error_count"] == 1
    assert not ProductVariant.objects.filter(sku="PNT-BLU-1L").exists()

    good_csv = (
        "business_unit_slug,category_name,brand_name,product_name,colour,sku,barcode,size_label,"
        "uom_code,buying_cost_kobo,retail_price_kobo,wholesale_price_kobo,min_wholesale_qty,low_stock_threshold,is_published_online\n"
        f"{poultry.slug},Fresh Eggs,,Farm Eggs,,EGG-CRT-30,,1 Crate (30 eggs),crate,350000,480000,450000,10,5,true\n"
    )
    commit = o_client.post("/api/v1/catalog/import/commit/", {"csv_text": good_csv}, format="json")
    assert commit.status_code == 200
    assert commit.json()["created_count"] == 1
    assert ProductVariant.objects.filter(sku="EGG-CRT-30").exists()

    export_resp = o_client.get("/api/v1/catalog/export/")
    assert export_resp.status_code == 200
    assert "EGG-CRT-30" in export_resp.content.decode("utf-8")
