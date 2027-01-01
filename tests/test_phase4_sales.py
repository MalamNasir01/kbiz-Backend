from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from urllib.parse import unquote

import pytest
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.business_units.models import BusinessUnit, SystemSetting, UnitOfMeasure
from apps.catalog.models import Category, Product, ProductVariant
from apps.inventory.models import MovementType, StockBalance
from apps.inventory.services import reconcile_stock, record_stock_movement
from apps.sales.models import DeliveryZone, OrderStatus, PaymentStatus, Sale
from apps.sales.services import transition_order_status


def _setup_two_online_products():
    call_command("seed_business_units")
    setting = SystemSetting.get_solo()
    setting.whatsapp_number_e164 = "+2348031234567"
    setting.save()

    paint = BusinessUnit.objects.get(slug="paint-shop")
    poultry = BusinessUnit.objects.get(slug="poultry")
    tin = UnitOfMeasure.objects.get(code="tin")
    crate = UnitOfMeasure.objects.get(code="crate")

    paint_cat = Category.objects.create(business_unit=paint, name="Emulsion")
    egg_cat = Category.objects.create(business_unit=poultry, name="Eggs")

    p_paint = Product.objects.create(
        business_unit=paint, category=paint_cat, name="Satin White Paint", colour="White"
    )
    v_paint = ProductVariant.objects.create(
        product=p_paint,
        business_unit=paint,
        sku="PNT-SW-4L",
        size_label="4L",
        uom=tin,
        buying_cost_kobo=400_000,
        retail_price_kobo=600_000,
        wholesale_price_kobo=500_000,
        min_wholesale_qty=Decimal("5"),
        low_stock_threshold=Decimal("2"),
    )
    StockBalance.objects.create(variant=v_paint, business_unit=paint)
    record_stock_movement(
        variant_id=v_paint.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("10"),
        unit_cost_kobo=400_000,
    )

    p_eggs = Product.objects.create(business_unit=poultry, category=egg_cat, name="Fresh Farm Eggs")
    v_eggs = ProductVariant.objects.create(
        product=p_eggs,
        business_unit=poultry,
        sku="EGG-30",
        size_label="1 Crate",
        uom=crate,
        buying_cost_kobo=300_000,
        retail_price_kobo=450_000,
        wholesale_price_kobo=420_000,
        min_wholesale_qty=Decimal("10"),
    )
    StockBalance.objects.create(variant=v_eggs, business_unit=poultry)
    record_stock_movement(
        variant_id=v_eggs.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("20"),
        unit_cost_kobo=300_000,
    )
    return v_paint, v_eggs


@pytest.mark.django_db
def test_multi_unit_whatsapp_checkout_omits_address_and_reserves_stock():
    v_paint, v_eggs = _setup_two_online_products()
    DeliveryZone.objects.create(state="Kano", area_name="Nassarawa GRA", fee_kobo=250_000)

    client = APIClient()
    # Public storefront lists products without buying_cost_kobo
    browse = client.get("/api/v1/storefront/products/?business_unit=paint-shop&colour=White&size=4L")
    assert browse.status_code == 200
    assert browse.json()["count"] == 1
    assert "buying_cost_kobo" not in str(browse.json())

    secret_address = "Plot 44 Confidential Street, Behind Central Mosque"
    resp = client.post(
        "/api/v1/storefront/orders/",
        {
            "customer_name": "Amina Bello",
            "customer_phone": "0809 555 0199",
            "delivery_address": secret_address,
            "delivery_state": "Kano",
            "delivery_area": "Nassarawa GRA",
            "delivery_note": "Call on arrival",
            "items": [
                {"variant_id": str(v_paint.id), "qty": "5"},  # hits wholesale price (500,000)
                {"variant_id": str(v_eggs.id), "qty": "2"},   # retail price (450,000)
            ],
        },
        format="json",
    )
    assert resp.status_code == 201
    data = resp.json()
    # Auto-split into 2 unit orders sharing one checkout_group_id
    assert len(data["orders"]) == 2
    wa_decoded = unquote(data["whatsapp_url"])
    assert "https://wa.me/2348031234567?text=" in data["whatsapp_url"]
    assert secret_address not in wa_decoded
    for order in data["orders"]:
        assert order["order_number"] in wa_decoded

    paint_order = next(o for o in data["orders"] if o["business_unit_name"] == "Paint Shop")
    assert paint_order["lines"][0]["pricing_tier"] == "wholesale"
    assert paint_order["subtotal_kobo"] == 2_500_000
    assert paint_order["delivery_fee_kobo"] == 250_000
    assert paint_order["total_kobo"] == 2_750_000

    # Stock is reserved (not yet deducted from on_hand)
    paint_bal = StockBalance.objects.get(variant=v_paint)
    assert paint_bal.on_hand_qty == Decimal("10.000")
    assert paint_bal.reserved_qty == Decimal("5.000")
    assert paint_bal.available_qty == Decimal("5.000")

    # Customer can track order using Nigerian phone format
    track = client.get(
        f"/api/v1/storefront/orders/track/?order_number={paint_order['order_number']}&phone=08095550199"
    )
    assert track.status_code == 200
    assert track.json()["status"] == "new"


@pytest.mark.django_db
def test_expired_unconfirmed_order_releases_stock_exact_once():
    v_paint, _ = _setup_two_online_products()
    client = APIClient()
    resp = client.post(
        "/api/v1/storefront/orders/",
        {
            "customer_name": "Musa Ibrahim",
            "customer_phone": "+2348031112233",
            "delivery_address": "No 12 Airport Road",
            "delivery_state": "Abuja",
            "delivery_area": "Unmapped Area",
            "items": [{"variant_id": str(v_paint.id), "qty": "3"}],
        },
        format="json",
    )
    assert resp.status_code == 201
    order_id = resp.json()["orders"][0]["id"]
    assert resp.json()["orders"][0]["delivery_fee_kobo"] is None

    # Force reservation expiry into the past and run expiry command TWICE
    Sale.objects.filter(id=order_id).update(
        reservation_expires_at=timezone.now() - timedelta(minutes=5)
    )
    call_command("expire_unconfirmed_orders")
    call_command("expire_unconfirmed_orders")

    sale = Sale.objects.get(id=order_id)
    assert sale.status == OrderStatus.CANCELLED
    bal = StockBalance.objects.get(variant=v_paint)
    assert bal.on_hand_qty == Decimal("10.000")
    assert bal.reserved_qty == Decimal("0.000")
    assert bal.available_qty == Decimal("10.000")
    assert reconcile_stock()["is_reconciled"] is True


@pytest.mark.django_db
def test_order_lifecycle_and_partial_refund_with_and_without_stock_return():
    v_paint, _ = _setup_two_online_products()
    owner = User.objects.create_owner("owner-sales@kwargana.test", "StrongPass!2026")
    pub_client = APIClient()
    checkout = pub_client.post(
        "/api/v1/storefront/orders/",
        {
            "customer_name": "Chinedu Okafor",
            "customer_phone": "08023334455",
            "delivery_address": "15 Broad St",
            "delivery_state": "Lagos",
            "delivery_area": "Ikeja",
            "items": [{"variant_id": str(v_paint.id), "qty": "4"}],
        },
        format="json",
    )
    assert checkout.status_code == 201
    order = checkout.json()["orders"][0]
    order_id = order["id"]
    line_id = order["lines"][0]["id"]

    adm = APIClient()
    adm.force_authenticate(user=owner)

    # Set delivery fee manually
    fee_resp = adm.patch(
        f"/api/v1/orders/{order_id}/delivery-fee/",
        {"delivery_fee_kobo": 100_000},
        format="json",
    )
    assert fee_resp.status_code == 200
    assert fee_resp.json()["total_kobo"] == 2_500_000

    # Invalid skip new -> delivered is rejected
    assert (
        adm.post(f"/api/v1/orders/{order_id}/transition/", {"status": "delivered"}, format="json")
        .status_code
        == 400
    )

    # Valid transitions: new -> confirmed -> packed (deducts stock!) -> out_for_delivery -> delivered
    assert (
        adm.post(f"/api/v1/orders/{order_id}/transition/", {"status": "confirmed"}, format="json")
        .status_code
        == 200
    )
    assert (
        adm.post(f"/api/v1/orders/{order_id}/transition/", {"status": "packed"}, format="json")
        .status_code
        == 200
    )
    bal = StockBalance.objects.get(variant=v_paint)
    assert bal.on_hand_qty == Decimal("6.000")
    assert bal.reserved_qty == Decimal("0.000")

    assert (
        adm.post(
            f"/api/v1/orders/{order_id}/transition/",
            {"status": "out_for_delivery"},
            format="json",
        ).status_code
        == 200
    )
    assert (
        adm.post(f"/api/v1/orders/{order_id}/transition/", {"status": "delivered"}, format="json")
        .status_code
        == 200
    )

    # Record payment
    pay_resp = adm.post(
        f"/api/v1/orders/{order_id}/payments/",
        {"method": "bank_transfer", "amount_kobo": 2_500_000, "reference": "GTB-991"},
        format="json",
    )
    assert pay_resp.status_code == 201
    sale = Sale.objects.get(id=order_id)
    assert sale.payment_status == PaymentStatus.PAID

    # Partial refund #1: 1 tin WITH return_to_stock=True -> on_hand increases 6 -> 7
    r1 = adm.post(
        f"/api/v1/orders/{order_id}/refunds/",
        {
            "method": "cash",
            "reason": "Customer returned 1 unopened tin",
            "lines": [
                {
                    "sale_line_id": line_id,
                    "qty_refunded": "1",
                    "refund_amount_kobo": 600_000,
                    "return_to_stock": True,
                }
            ],
        },
        format="json",
    )
    assert r1.status_code == 201
    sale.refresh_from_db()
    bal.refresh_from_db()
    assert sale.payment_status == PaymentStatus.PARTIALLY_REFUNDED
    assert bal.on_hand_qty == Decimal("7.000")

    # Partial refund #2: 1 tin WITHOUT return_to_stock (damaged) -> on_hand stays 7!
    r2 = adm.post(
        f"/api/v1/orders/{order_id}/refunds/",
        {
            "method": "bank_transfer",
            "reason": "1 tin dented in transit, not returnable",
            "lines": [
                {
                    "sale_line_id": line_id,
                    "qty_refunded": "1",
                    "refund_amount_kobo": 600_000,
                    "return_to_stock": False,
                }
            ],
        },
        format="json",
    )
    assert r2.status_code == 201
    bal.refresh_from_db()
    assert bal.on_hand_qty == Decimal("7.000")
    assert reconcile_stock()["is_reconciled"] is True


def _mixed_checkout(v_paint, v_eggs):
    resp = APIClient().post(
        "/api/v1/storefront/orders/",
        {
            "customer_name": "Amina Bello",
            "customer_phone": "0809 555 0199",
            "delivery_address": "Plot 44",
            "delivery_state": "Kano",
            "delivery_area": "Nassarawa GRA",
            "items": [
                {"variant_id": str(v_paint.id), "qty": "1"},
                {"variant_id": str(v_eggs.id), "qty": "1"},
            ],
        },
        format="json",
    )
    assert resp.status_code == 201, resp.content
    orders = Sale.objects.filter(checkout_group_id=resp.json()["checkout_group_id"])
    return (
        resp.json(),
        orders.get(business_unit=v_paint.business_unit),
        orders.get(business_unit=v_eggs.business_unit),
    )


@pytest.mark.django_db
def test_one_checkout_from_two_shops_pays_delivery_once():
    v_paint, v_eggs = _setup_two_online_products()
    DeliveryZone.objects.create(state="Kano", area_name="Nassarawa GRA", fee_kobo=250_000)

    data, paint, eggs = _mixed_checkout(v_paint, v_eggs)

    assert (paint.delivery_fee_kobo, eggs.delivery_fee_kobo) == (250_000, 0)
    assert paint.total_kobo + eggs.total_kobo == 600_000 + 450_000 + 250_000
    message = unquote(data["whatsapp_url"])
    assert "Total: ₦13,000.00" in message
    assert f"Delivery fee: Included in order {paint.order_number}" in message


@pytest.mark.django_db
def test_unknown_area_asks_for_one_delivery_fee_not_two():
    v_paint, v_eggs = _setup_two_online_products()
    _, paint, eggs = _mixed_checkout(v_paint, v_eggs)
    assert (paint.delivery_fee_kobo, eggs.delivery_fee_kobo) == (None, 0)


@pytest.mark.django_db
@pytest.mark.parametrize("how", ["cancelled", "expired"])
def test_delivery_fee_moves_when_the_order_carrying_it_is_cancelled(how):
    v_paint, v_eggs = _setup_two_online_products()
    DeliveryZone.objects.create(state="Kano", area_name="Nassarawa GRA", fee_kobo=250_000)
    _, paint, eggs = _mixed_checkout(v_paint, v_eggs)
    owner = User.objects.create_owner("owner-fee@kwargana.test", "StrongPass!2026")

    transition_order_status(eggs, OrderStatus.CONFIRMED, actor=owner)
    if how == "cancelled":
        transition_order_status(paint, OrderStatus.CANCELLED, actor=owner)
    else:
        Sale.objects.filter(id=paint.id).update(
            reservation_expires_at=timezone.now() - timedelta(minutes=5)
        )
        call_command("expire_unconfirmed_orders")

    eggs.refresh_from_db()
    assert eggs.delivery_fee_kobo == 250_000
    assert eggs.total_kobo == 450_000 + 250_000


@pytest.mark.django_db
def test_delivery_fee_is_not_moved_onto_an_order_already_paid():
    v_paint, v_eggs = _setup_two_online_products()
    DeliveryZone.objects.create(state="Kano", area_name="Nassarawa GRA", fee_kobo=250_000)
    _, paint, eggs = _mixed_checkout(v_paint, v_eggs)
    Sale.objects.filter(id=eggs.id).update(payment_status=PaymentStatus.PAID)
    owner = User.objects.create_owner("owner-fee@kwargana.test", "StrongPass!2026")

    transition_order_status(paint, OrderStatus.CANCELLED, actor=owner)

    eggs.refresh_from_db()
    assert eggs.total_kobo == 450_000
