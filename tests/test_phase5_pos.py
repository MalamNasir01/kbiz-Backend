from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.business_units.models import BusinessUnit, UnitOfMeasure
from apps.catalog.models import Category, Product, ProductVariant
from apps.inventory.models import (
    ConflictStatus,
    MovementType,
    OfflineStockConflict,
    StockBalance,
    StockMovement,
)
from apps.inventory.services import reconcile_stock, record_stock_movement
from apps.pos.models import PosDevice
from apps.sales.documents import render_invoice_html
from apps.sales.models import Sale


def _seed_pos_fixture():
    call_command("seed_business_units")
    paint = BusinessUnit.objects.get(slug="paint-shop")
    tin = UnitOfMeasure.objects.get(code="tin")
    cat = Category.objects.create(business_unit=paint, name="Gloss")
    prod = Product.objects.create(business_unit=paint, category=cat, name="Gloss Red 4L", colour="Red")
    variant = ProductVariant.objects.create(
        product=prod,
        business_unit=paint,
        sku="PNT-GR-4L",
        barcode="615000123456",
        size_label="4L",
        uom=tin,
        buying_cost_kobo=400_000,
        retail_price_kobo=600_000,
        wholesale_price_kobo=550_000,
        min_wholesale_qty=Decimal("5"),
    )
    StockBalance.objects.create(variant=variant, business_unit=paint)
    record_stock_movement(
        variant_id=variant.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("10"),
        unit_cost_kobo=400_000,
    )
    PosDevice.objects.create(business_unit=paint, device_code="POS01", name="Front Counter")

    cashier = User.objects.create_user(
        "cashier-pos@kwargana.test", "StrongPass!2026", full_name="POS Cashier", role=UserRole.CASHIER
    )
    UserBusinessUnitMembership.objects.create(
        user=cashier, business_unit=paint, max_discount_bps=500  # 5% max
    )
    owner = User.objects.create_owner("owner-pos@kwargana.test", "StrongPass!2026")
    return paint, variant, cashier, owner


@pytest.mark.django_db
def test_offline_sale_synced_three_times_creates_one_sale_and_one_deduction():
    paint, variant, cashier, _ = _seed_pos_fixture()
    client = APIClient()
    client.force_authenticate(user=cashier)

    # Bootstrap omits all cost/profit fields
    boot = client.get("/api/v1/pos/bootstrap/")
    assert boot.status_code == 200
    assert "buying_cost_kobo" not in str(boot.json())
    assert boot.json()["units"][0]["max_discount_bps"] == 500

    client_uuid = str(uuid.uuid4())
    payload = {
        "sales": [
            {
                "client_uuid": client_uuid,
                "business_unit": str(paint.id),
                "items": [{"variant_id": str(variant.id), "qty": "2"}],
                "payment_method": "cash",
                "device_code": "POS01",
                "offline_receipt_number": "POS01-000001",
                "offline_occurred_at": timezone.now().isoformat(),
            }
        ]
    }

    r1 = client.post("/api/v1/pos/sync/", payload, format="json")
    r2 = client.post("/api/v1/pos/sync/", payload, format="json")
    r3 = client.post("/api/v1/pos/sync/", payload, format="json")

    assert r1.status_code == 200 and r1.json()["results"][0]["created"] is True
    assert r2.status_code == 200 and r2.json()["results"][0]["created"] is False
    assert r3.status_code == 200 and r3.json()["results"][0]["created"] is False

    assert Sale.objects.filter(client_uuid=client_uuid).count() == 1
    assert StockMovement.objects.filter(variant=variant, movement_type=MovementType.SALE).count() == 1
    assert StockBalance.objects.get(variant=variant).on_hand_qty == Decimal("8.000")
    assert reconcile_stock()["is_reconciled"] is True


@pytest.mark.django_db
def test_offline_oversell_is_kept_flagged_and_reconciled():
    paint, variant, cashier, owner = _seed_pos_fixture()
    c_client = APIClient()
    c_client.force_authenticate(user=cashier)

    # Server has 10; offline terminal sells 13
    payload = {
        "sales": [
            {
                "client_uuid": str(uuid.uuid4()),
                "business_unit": str(paint.id),
                "items": [{"variant_id": str(variant.id), "qty": "13"}],
                "payment_method": "cash",
                "device_code": "POS01",
                "offline_receipt_number": "POS01-000002",
                "offline_occurred_at": timezone.now().isoformat(),
            }
        ]
    }
    resp = c_client.post("/api/v1/pos/sync/", payload, format="json")
    assert resp.status_code == 200
    res = resp.json()["results"][0]
    assert res["created"] is True
    assert res["conflict_count"] == 1

    bal = StockBalance.objects.get(variant=variant)
    assert bal.on_hand_qty == Decimal("-3.000")
    assert reconcile_stock()["is_reconciled"] is True

    conflict = OfflineStockConflict.objects.get(variant=variant)
    assert conflict.status == ConflictStatus.OPEN
    assert conflict.shortfall_qty == Decimal("3.000")

    # Manager/Owner can resolve the conflict
    o_client = APIClient()
    o_client.force_authenticate(user=owner)
    resolve = o_client.post(
        f"/api/v1/inventory/offline-conflicts/{conflict.id}/resolve/",
        {"resolution_note": "Recorded missing supplier delivery of 5 tins."},
        format="json",
    )
    assert resolve.status_code == 200
    assert resolve.json()["status"] == "resolved"


@pytest.mark.django_db
def test_cashier_discount_limit_shifts_receipt_copy_and_invoice_html():
    paint, variant, cashier, owner = _seed_pos_fixture()
    c_client = APIClient()
    c_client.force_authenticate(user=cashier)

    # Open shift with ₦5,000 opening cash
    shift_resp = c_client.post(
        "/api/v1/pos/shifts/",
        {"business_unit": str(paint.id), "opening_cash_kobo": 500_000},
        format="json",
    )
    assert shift_resp.status_code == 201
    shift_id = shift_resp.json()["id"]

    # Exceeding 5% discount limit (subtotal 600,000 -> max 30,000) must be denied
    too_much = c_client.post(
        "/api/v1/pos/sales/",
        {
            "client_uuid": str(uuid.uuid4()),
            "business_unit": str(paint.id),
            "shift_id": shift_id,
            "items": [{"variant_id": str(variant.id), "qty": "1"}],
            "discount_kobo": 50_000,
            "payment_method": "cash",
        },
        format="json",
    )
    assert too_much.status_code == 403

    # Within 5% limit (30,000) succeeds -> total 570,000
    ok_sale = c_client.post(
        "/api/v1/pos/sales/",
        {
            "client_uuid": str(uuid.uuid4()),
            "business_unit": str(paint.id),
            "shift_id": shift_id,
            "items": [{"variant_id": str(variant.id), "qty": "1"}],
            "discount_kobo": 30_000,
            "payment_method": "cash",
        },
        format="json",
    )
    assert ok_sale.status_code == 201
    sale_id = ok_sale.json()["id"]
    assert ok_sale.json()["total_kobo"] == 570_000

    # Close shift: expected = 500,000 + 570,000 = 1,070,000; counted = 1,060,000 -> diff = -10,000
    close_resp = c_client.post(
        f"/api/v1/pos/shifts/{shift_id}/close/",
        {"counted_cash_kobo": 1_060_000, "closing_note": "Short ₦100 change"},
        format="json",
    )
    assert close_resp.status_code == 200
    assert close_resp.json()["expected_cash_kobo"] == 1_070_000
    assert close_resp.json()["difference_kobo"] == -10_000

    # Receipt print #1 -> is_copy=False; print #2 -> is_copy=True
    p1 = c_client.post(f"/api/v1/orders/{sale_id}/receipt/")
    p2 = c_client.post(f"/api/v1/orders/{sale_id}/receipt/")
    assert p1.status_code == 200 and p1.json()["is_copy"] is False
    assert p2.status_code == 200 and p2.json()["is_copy"] is True

    # Invoice HTML includes unique invoice number & Naira currency
    sale = Sale.objects.select_related("business_unit").prefetch_related("lines").get(id=sale_id)
    html = render_invoice_html(sale)
    assert "INV-" in html
    assert "₦5,700.00" in html


def _offline_sale(paint, variant, **extra):
    return {
        "client_uuid": str(uuid.uuid4()),
        "business_unit": str(paint.id),
        "items": [{"variant_id": str(variant.id), "qty": "1"}],
        "payment_method": "cash",
        "device_code": "TAB2CD",
        "offline_occurred_at": timezone.now().isoformat(),
        **extra,
    }


@pytest.mark.django_db
def test_sync_saves_good_sales_and_reports_each_bad_one():
    paint, variant, cashier, _ = _seed_pos_fixture()
    client = APIClient()
    client.force_authenticate(user=cashier)
    good = [_offline_sale(paint, variant) for _ in range(2)]
    bad = [
        _offline_sale(paint, variant, discount_kobo=300_000),  # over the cashier's 5%
        _offline_sale(paint, variant, items=[]),  # malformed
        _offline_sale(paint, variant, shift_id=str(uuid.uuid4())),  # unknown shift
        _offline_sale(paint, variant, business_unit=str(uuid.uuid4())),  # no access
    ]

    resp = client.post("/api/v1/pos/sync/", {"sales": [good[0], *bad, good[1]]}, format="json")

    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert [r["client_uuid"] for r in body["results"]] == [s["client_uuid"] for s in good]
    assert [r["client_uuid"] for r in body["rejected"]] == [s["client_uuid"] for s in bad]
    assert all(r["detail"] for r in body["rejected"])
    assert "Discount exceeds" in body["rejected"][0]["detail"]
    assert Sale.objects.count() == 2
    assert StockBalance.objects.get(variant=variant).on_hand_qty == Decimal("8.000")
    assert reconcile_stock()["is_reconciled"] is True


@pytest.mark.django_db
def test_unexpected_error_on_one_sale_does_not_lose_the_others(monkeypatch):
    from apps.pos import views

    paint, variant, cashier, _ = _seed_pos_fixture()
    client = APIClient()
    client.force_authenticate(user=cashier)
    sales = [_offline_sale(paint, variant) for _ in range(2)]
    real = views.process_pos_sale

    def flaky(**kwargs):
        if str(kwargs["client_uuid"]) == sales[0]["client_uuid"]:
            raise RuntimeError("secret internal text")
        return real(**kwargs)

    monkeypatch.setattr(views, "process_pos_sale", flaky)
    body = client.post("/api/v1/pos/sync/", {"sales": sales}, format="json").json()

    assert [r["client_uuid"] for r in body["results"]] == [sales[1]["client_uuid"]]
    assert "secret" not in body["rejected"][0]["detail"]


@pytest.mark.django_db
@pytest.mark.parametrize("payload", [{}, {"sales": []}, {"sales": "x"}])
def test_sync_without_sales_is_refused(payload):
    _, _, cashier, _ = _seed_pos_fixture()
    client = APIClient()
    client.force_authenticate(user=cashier)
    assert client.post("/api/v1/pos/sync/", payload, format="json").status_code == 400


@pytest.mark.django_db
def test_bootstrap_returns_only_my_open_shift_so_a_refresh_can_resume_it():
    paint, variant, cashier, owner = _seed_pos_fixture()
    client = APIClient()
    client.force_authenticate(user=cashier)
    shift = client.post(
        "/api/v1/pos/shifts/",
        {"business_unit": str(paint.id), "opening_cash_kobo": 1_000_000},
        format="json",
    ).json()

    boot = client.get("/api/v1/pos/bootstrap/").json()
    assert [s["id"] for s in boot["open_shifts"]] == [shift["id"]]

    owner_client = APIClient()
    owner_client.force_authenticate(user=owner)
    assert owner_client.get("/api/v1/pos/bootstrap/").json()["open_shifts"] == []

    # A sale made after the refresh still counts towards the same cash drawer
    client.post(
        "/api/v1/pos/sync/",
        {"sales": [_offline_sale(paint, variant, shift_id=boot["open_shifts"][0]["id"])]},
        format="json",
    )
    closed = client.post(
        f"/api/v1/pos/shifts/{shift['id']}/close/", {"counted_cash_kobo": 1_600_000}, format="json"
    ).json()
    assert closed["expected_cash_kobo"] == 1_600_000
    assert closed["difference_kobo"] == 0
    assert client.get("/api/v1/pos/bootstrap/").json()["open_shifts"] == []
