from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pyotp
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import (
    CustomerProfile,
    User,
    UserBusinessUnitMembership,
    UserRole,
)
from apps.business_units.models import BusinessUnit, SystemSetting, UnitOfMeasure
from apps.catalog.models import Category, Product, ProductVariant
from apps.crops.models import Field, PlantingCycle
from apps.crops.services import record_crop_harvest, record_crop_input_usage
from apps.finance.models import ExpenseCategory
from apps.inventory.models import MovementType, StockBalance
from apps.inventory.services import reconcile_stock, record_stock_movement
from apps.pos.services import PosSaleLineInput, process_pos_sale
from apps.poultry.models import FlockBatch
from apps.poultry.services import record_flock_daily_log
from apps.purchasing.models import Purchase, PurchaseLine, Supplier
from apps.reports.services import generate_and_send_daily_report
from apps.sales.documents import PdfUnavailable, render_html_to_pdf_bytes, render_invoice_html
from apps.sales.models import OrderStatus, PaymentMethod
from apps.sales.services import (
    CheckoutItemInput,
    RefundLineInput,
    create_website_checkout,
    record_sale_payment,
    record_sale_refund,
    transition_order_status,
)


def _setup_units_and_users():
    owner = User.objects.create_user(
        email="owner8@kwargana.test", password="OwnerPassword123!", role=UserRole.OWNER
    )
    cashier = User.objects.create_user(
        email="cashier8@kwargana.test", password="CashierPassword123!", role=UserRole.CASHIER
    )
    farm_staff = User.objects.create_user(
        email="farm8@kwargana.test", password="FarmPassword123!", role=UserRole.FARM_STAFF
    )
    customer = User.objects.create_user(
        email="customer8@kwargana.test",
        password="CustomerPassword123!",
        role=UserRole.CUSTOMER,
        full_name="Amina Customer",
        phone_e164="+2348031112222",
    )

    paint = BusinessUnit.objects.create(
        name="Paint Shop", slug="paint-shop", receipt_prefix="PNT", sells_online=True
    )
    poultry = BusinessUnit.objects.create(
        name="Poultry",
        slug="poultry",
        receipt_prefix="PLT",
        sells_online=True,
        enable_poultry=True,
    )
    crops = BusinessUnit.objects.create(
        name="Crop Farm",
        slug="crop-farm",
        receipt_prefix="CRP",
        sells_online=True,
        enable_crops=True,
    )

    UserBusinessUnitMembership.objects.create(user=cashier, business_unit=paint, max_discount_bps=500)
    UserBusinessUnitMembership.objects.create(user=farm_staff, business_unit=poultry)
    UserBusinessUnitMembership.objects.create(user=farm_staff, business_unit=crops)

    return owner, cashier, farm_staff, customer, paint, poultry, crops


@pytest.mark.django_db
def test_full_simulated_week_stock_reconciliation():
    """
    Section 13 required test:
    Stock on hand equals the sum of movements after a full simulated week
    across purchases, storefront sales, POS online & offline sales, returns,
    damages, poultry feed/eggs, and crop inputs/harvests.
    """
    owner, cashier, farm_staff, _, paint, poultry, crops = _setup_units_and_users()

    uom_tin = UnitOfMeasure.objects.create(code="tin", name="Tin")
    uom_kg = UnitOfMeasure.objects.create(code="kg", name="Kilogram", allow_decimal=True)
    uom_egg = UnitOfMeasure.objects.create(code="egg", name="Egg")
    uom_bag = UnitOfMeasure.objects.create(code="bag", name="Bag")

    cat_paint = Category.objects.create(business_unit=paint, name="Emulsion")
    cat_poultry = Category.objects.create(business_unit=poultry, name="Poultry Items")
    cat_crop = Category.objects.create(business_unit=crops, name="Farm Produce")

    p_paint = Product.objects.create(business_unit=paint, category=cat_paint, name="Silk Emulsion")
    v_paint = ProductVariant.objects.create(
        product=p_paint,
        business_unit=paint,
        sku="WK-PNT-20L",
        size_label="20L",
        uom=uom_tin,
        retail_price_kobo=2_500_000,
        wholesale_price_kobo=2_200_000,
        min_wholesale_qty=Decimal("5.000"),
    )
    StockBalance.objects.create(variant=v_paint, business_unit=paint)

    p_feed = Product.objects.create(business_unit=poultry, category=cat_poultry, name="Layer Mash")
    v_feed = ProductVariant.objects.create(
        product=p_feed,
        business_unit=poultry,
        sku="WK-FEED-KG",
        size_label="1kg",
        uom=uom_kg,
        buying_cost_kobo=50_000,
        retail_price_kobo=70_000,
        wholesale_price_kobo=65_000,
    )
    StockBalance.objects.create(variant=v_feed, business_unit=poultry)

    p_egg = Product.objects.create(business_unit=poultry, category=cat_poultry, name="Table Eggs")
    v_egg = ProductVariant.objects.create(
        product=p_egg,
        business_unit=poultry,
        sku="WK-EGG-1",
        size_label="1 Egg",
        uom=uom_egg,
        retail_price_kobo=18_000,
        wholesale_price_kobo=15_000,
    )
    StockBalance.objects.create(variant=v_egg, business_unit=poultry)

    p_fert = Product.objects.create(business_unit=crops, category=cat_crop, name="NPK Fertilizer")
    v_fert = ProductVariant.objects.create(
        product=p_fert,
        business_unit=crops,
        sku="WK-FERT-KG",
        size_label="1kg",
        uom=uom_kg,
        buying_cost_kobo=90_000,
        retail_price_kobo=120_000,
        wholesale_price_kobo=110_000,
    )
    StockBalance.objects.create(variant=v_fert, business_unit=crops)

    p_maize = Product.objects.create(business_unit=crops, category=cat_crop, name="Dry Maize")
    v_maize = ProductVariant.objects.create(
        product=p_maize,
        business_unit=crops,
        sku="WK-MAIZE-BAG",
        size_label="100kg Bag",
        uom=uom_bag,
        retail_price_kobo=4_500_000,
        wholesale_price_kobo=4_200_000,
    )
    StockBalance.objects.create(variant=v_maize, business_unit=crops)

    # Day 1: Receive supplier purchases via API
    owner_client = APIClient()
    owner_client.force_authenticate(user=owner)
    sup = Supplier.objects.create(name="Kwargana Wholesale Supply")
    po1 = Purchase.objects.create(business_unit=paint, supplier=sup, created_by=owner)
    PurchaseLine.objects.create(
        purchase=po1, variant=v_paint, qty=Decimal("20.000"), unit_cost_kobo=1_800_000
    )
    assert owner_client.post(f"/api/v1/purchases/{po1.id}/receive/").status_code == 200

    po2 = Purchase.objects.create(business_unit=poultry, supplier=sup, created_by=owner)
    PurchaseLine.objects.create(
        purchase=po2, variant=v_feed, qty=Decimal("200.000"), unit_cost_kobo=50_000
    )
    assert owner_client.post(f"/api/v1/purchases/{po2.id}/receive/").status_code == 200

    po3 = Purchase.objects.create(business_unit=crops, supplier=sup, created_by=owner)
    PurchaseLine.objects.create(
        purchase=po3, variant=v_fert, qty=Decimal("100.000"), unit_cost_kobo=90_000
    )
    assert owner_client.post(f"/api/v1/purchases/{po3.id}/receive/").status_code == 200

    # Day 2: Storefront order -> confirm -> pay -> pack -> deliver
    co = create_website_checkout(
        customer_name="Bala Buyer",
        customer_phone="08035556666",
        delivery_address="Plot 12 Ahmadu Bello Way",
        delivery_state="Kaduna",
        delivery_area="Barnawa",
        delivery_note="",
        items=[CheckoutItemInput(variant_id=v_paint.id, qty=Decimal("5.000"))],
    )
    order = co.orders[0]
    transition_order_status(order, OrderStatus.CONFIRMED, actor=owner)
    record_sale_payment(order, method=PaymentMethod.BANK_TRANSFER, amount_kobo=order.total_kobo, actor=owner)
    transition_order_status(order, OrderStatus.PACKED, actor=owner)
    transition_order_status(order, OrderStatus.OUT_FOR_DELIVERY, actor=owner)
    transition_order_status(order, OrderStatus.DELIVERED, actor=owner)

    # Day 3: Partial refund (1 tin returned to stock, 1 tin not returned)
    line = order.lines.first()
    assert line is not None
    record_sale_refund(
        order,
        lines=[
            RefundLineInput(
                sale_line_id=line.id,
                qty_refunded=Decimal("1.000"),
                refund_amount_kobo=line.unit_price_kobo,
                return_to_stock=True,
            )
        ],
        method=PaymentMethod.CASH,
        reason="Customer bought extra",
        actor=owner,
    )
    record_sale_refund(
        order,
        lines=[
            RefundLineInput(
                sale_line_id=line.id,
                qty_refunded=Decimal("1.000"),
                refund_amount_kobo=line.unit_price_kobo,
                return_to_stock=False,
            )
        ],
        method=PaymentMethod.CASH,
        reason="Damaged in transit",
        actor=owner,
    )

    # Day 4: POS online sale & offline POS sale + damage adjustment
    process_pos_sale(
        business_unit_id=paint.id,
        items=[PosSaleLineInput(variant_id=v_paint.id, qty=Decimal("3.000"))],
        payment_method=PaymentMethod.CASH,
        actor=cashier,
        client_uuid=uuid.uuid4(),
    )
    process_pos_sale(
        business_unit_id=paint.id,
        items=[PosSaleLineInput(variant_id=v_paint.id, qty=Decimal("2.000"))],
        payment_method=PaymentMethod.CARD_TERMINAL,
        actor=cashier,
        client_uuid=uuid.uuid4(),
        is_offline_sale=True,
        offline_occurred_at=timezone.now() - timedelta(hours=3),
        device_code="POS1",
        offline_receipt_number="PNT-POS1-0001",
    )
    record_stock_movement(
        variant_id=v_paint.id,
        movement_type=MovementType.DAMAGE,
        qty_delta=Decimal("-1.000"),
        reason="Leaking bucket",
        source_type="manual_adjustment",
        actor=owner,
    )

    # Day 5: Poultry daily log (feed deducted, eggs added)
    flock = FlockBatch.objects.create(
        business_unit=poultry,
        batch_code="WK-FLOCK-1",
        bird_type="Layers",
        arrival_date=date.today() - timedelta(days=30),
        starting_count=100,
        acquisition_cost_kobo=15_000_000,
        egg_variant=v_egg,
    )
    record_flock_daily_log(
        batch=flock,
        record_date=date.today(),
        deaths_count=1,
        death_cause="Heat",
        feed_variant=v_feed,
        feed_qty_used=Decimal("25.500"),
        egg_variant=v_egg,
        good_eggs_qty=Decimal("80.000"),
        broken_eggs_qty=Decimal("2.000"),
        medication_note="Vitamins",
        medication_cost_kobo=200_000,
        actor=farm_staff,
    )

    # Day 6: Crop input usage & harvest
    field = Field.objects.create(business_unit=crops, name="South Plot", area_value=Decimal("2.50"))
    cycle = PlantingCycle.objects.create(
        business_unit=crops,
        field=field,
        cycle_code="WK-MAIZE-1",
        crop_name="Maize",
        area_planted=Decimal("2.500"),
        planting_date=date.today() - timedelta(days=60),
        expected_harvest_date=date.today() + timedelta(days=30),
    )
    record_crop_input_usage(
        cycle=cycle,
        variant=v_fert,
        qty_used=Decimal("40.000"),
        usage_date=date.today(),
        notes="Top dressing",
        actor=farm_staff,
    )
    record_crop_harvest(
        cycle=cycle,
        harvest_variant=v_maize,
        harvested_qty=Decimal("15.000"),
        loss_qty=Decimal("1.000"),
        harvest_date=date.today(),
        notes="Dry harvest",
        actor=farm_staff,
    )

    # Day 7: Full stock reconciliation across ALL units
    recon = reconcile_stock()
    assert recon["is_reconciled"] is True
    assert recon["discrepancy_count"] == 0
    assert recon["checked_count"] == 5

    # Verify exact expected ending balances:
    # Paint: 20 - 5 + 1 - 3 - 2 - 1 = 10
    assert StockBalance.objects.get(variant=v_paint).on_hand_qty == Decimal("10.000")
    # Feed: 200 - 25.5 = 174.5
    assert StockBalance.objects.get(variant=v_feed).on_hand_qty == Decimal("174.500")
    # Eggs: +80
    assert StockBalance.objects.get(variant=v_egg).on_hand_qty == Decimal("80.000")
    # Fertilizer: 100 - 40 = 60
    assert StockBalance.objects.get(variant=v_fert).on_hand_qty == Decimal("60.000")
    # Maize: +15
    assert StockBalance.objects.get(variant=v_maize).on_hand_qty == Decimal("15.000")


@pytest.mark.django_db
def test_cors_blocks_disallowed_origin_and_sets_security_headers():
    """
    Section 13 required test:
    An origin that is not allowed is refused by CORS, while allowed origins succeed
    and security headers are enforced.
    """
    client = APIClient()

    bad = client.get("/healthz", HTTP_ORIGIN="https://evil-attacker.example")
    assert bad.status_code == 200
    assert "Access-Control-Allow-Origin" not in bad
    assert bad["X-Content-Type-Options"] == "nosniff"
    assert bad["X-Frame-Options"] == "DENY"
    assert "strict-origin-when-cross-origin" in bad["Referrer-Policy"]

    good = client.get("/healthz", HTTP_ORIGIN="http://localhost:5173")
    assert good.status_code == 200
    assert good["Access-Control-Allow-Origin"] == "http://localhost:5173"
    assert good["Access-Control-Allow-Credentials"] == "true"

    # Built-in Django admin is disabled (404)
    assert client.get("/admin/").status_code == 404


@pytest.mark.django_db
def test_rbac_boundaries_and_input_validation():
    owner, cashier, farm_staff, customer, paint, poultry, _ = _setup_units_and_users()

    # Farm staff denied POS access
    farm_client = APIClient()
    farm_client.force_authenticate(user=farm_staff)
    assert farm_client.get("/api/v1/pos/bootstrap/").status_code == 403
    assert farm_client.post("/api/v1/pos/sales/", {}, format="json").status_code == 403

    # Customer can read/update own profile (cannot self-promote is_wholesale) and cannot access staff APIs
    cust_client = APIClient()
    cust_client.force_authenticate(user=customer)
    prof = cust_client.get("/api/v1/storefront/my-profile/")
    assert prof.status_code == 200
    assert prof.data["is_wholesale"] is False

    patch = cust_client.patch(
        "/api/v1/storefront/my-profile/",
        {"full_name": "Amina Updated", "is_wholesale": True},
        format="json",
    )
    assert patch.status_code == 200
    assert patch.data["full_name"] == "Amina Updated"
    assert patch.data["is_wholesale"] is False
    assert CustomerProfile.objects.get(user=customer).is_wholesale is False

    assert cust_client.get("/api/v1/storefront/my-orders/").status_code == 200
    assert cust_client.get("/api/v1/inventory/balances/").status_code == 403
    assert cust_client.get("/api/v1/reports/dashboard/").status_code == 403

    # Malformed UUID/date query params return 400 (never 500)
    owner_client = APIClient()
    owner_client.force_authenticate(user=owner)
    assert owner_client.get("/api/v1/reports/dashboard/?business_unit=not-a-uuid").status_code == 400
    assert owner_client.get("/api/v1/reports/dashboard/?range=custom&from=bad-date").status_code == 400
    assert owner_client.post("/api/v1/inventory/reconcile/?business_unit=bad-uuid").status_code == 400

    # Invalid receipt image upload rejected with 400
    exp_cat = ExpenseCategory.objects.create(business_unit=paint, name="Fuel")
    fake_svg = SimpleUploadedFile("xss.svg", b"<svg onload=alert(1)></svg>", content_type="image/svg+xml")
    resp = owner_client.post(
        "/api/v1/expenses/",
        {
            "business_unit": str(paint.id),
            "category": str(exp_cat.id),
            "amount_kobo": 100_000,
            "receipt_image": fake_svg,
        },
        format="multipart",
    )
    assert resp.status_code == 400


@pytest.mark.django_db
def test_2fa_verify_brute_force_triggers_lockout():
    owner = User.objects.create_user(
        email="owner2fa@kwargana.test", password="OwnerPassword123!", role=UserRole.OWNER
    )
    owner.totp_secret = pyotp.random_base32()
    owner.is_2fa_enabled = True
    owner.save()

    client = APIClient()
    login_resp = client.post(
        "/api/v1/auth/login/",
        {"email": "owner2fa@kwargana.test", "password": "OwnerPassword123!"},
        format="json",
    )
    assert login_resp.status_code == 200
    assert login_resp.data["status"] == "2fa_required"

    # 5 wrong TOTP codes -> 6th attempt hits 429 lockout
    for _ in range(5):
        r = client.post("/api/v1/auth/2fa/verify/", {"code": "000000"}, format="json")
        assert r.status_code == 401
    locked = client.post("/api/v1/auth/2fa/verify/", {"code": "000000"}, format="json")
    assert locked.status_code == 429


@pytest.mark.django_db
def test_invoice_and_daily_report_html_and_pdf_rendering():
    owner, _, _, _, paint, _, _ = _setup_units_and_users()
    uom = UnitOfMeasure.objects.create(code="tin", name="Tin")
    cat = Category.objects.create(business_unit=paint, name="Gloss")
    prod = Product.objects.create(business_unit=paint, category=cat, name="Gloss White")
    variant = ProductVariant.objects.create(
        product=prod,
        business_unit=paint,
        sku="PDF-GL-4L",
        size_label="4L",
        uom=uom,
        retail_price_kobo=1_500_000,
        wholesale_price_kobo=1_300_000,
    )
    StockBalance.objects.create(variant=variant, business_unit=paint)
    record_stock_movement(
        variant_id=variant.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("10.000"),
        unit_cost_kobo=1_000_000,
        reason="Opening",
        actor=owner,
    )
    res = process_pos_sale(
        business_unit_id=paint.id,
        items=[PosSaleLineInput(variant_id=variant.id, qty=Decimal("2.000"))],
        payment_method=PaymentMethod.CASH,
        actor=owner,
        client_uuid=uuid.uuid4(),
    )

    invoice_html = render_invoice_html(res.sale)
    assert "₦" in invoice_html
    assert res.sale.invoice_number in invoice_html

    setting = SystemSetting.get_solo()
    setting.daily_report_recipients = ["owner8@kwargana.test"]
    setting.save()
    report = generate_and_send_daily_report(date.today(), send_email=False)
    assert "₦" in report.pdf_html
    assert "Kwargana Biz Enterprise" in report.pdf_html

    # Verify real WeasyPrint PDF generation when native Pango/Cairo libs are installed (CI/Docker/Cloud Run)
    import os

    if os.environ.get("CI") == "true":
        pdf_bytes = render_html_to_pdf_bytes(invoice_html)
        daily_pdf = render_html_to_pdf_bytes(report.pdf_html)
        assert pdf_bytes.startswith(b"%PDF-")
        assert daily_pdf.startswith(b"%PDF-")
    else:
        try:
            pdf_bytes = render_html_to_pdf_bytes(invoice_html)
            daily_pdf = render_html_to_pdf_bytes(report.pdf_html)
            assert pdf_bytes.startswith(b"%PDF-")
            assert daily_pdf.startswith(b"%PDF-")
        except PdfUnavailable:
            pass
