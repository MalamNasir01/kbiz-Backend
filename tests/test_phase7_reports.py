from __future__ import annotations

import csv
import io
import uuid
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.core import mail
from django.core.management import call_command
from rest_framework.test import APIClient

from apps.accounts.models import User, UserBusinessUnitMembership, UserRole
from apps.business_units.models import BusinessUnit, UnitOfMeasure
from apps.catalog.models import Category, Product, ProductVariant
from apps.finance.models import Expense, ExpenseCategory
from apps.inventory.models import MovementType, StockBalance
from apps.inventory.services import reconcile_stock, record_stock_movement
from apps.pos.services import PosSaleLineInput, process_pos_sale
from apps.reports.models import DailyReportStatus
from apps.reports.services import generate_and_send_daily_report
from apps.sales.models import PaymentMethod
from apps.sales.services import (
    CheckoutItemInput,
    RefundLineInput,
    create_website_checkout,
    record_sale_payment,
    record_sale_refund,
    transition_order_status,
)

LAGOS = ZoneInfo("Africa/Lagos")


def _seed_reporting_fixture():
    call_command("seed_business_units")
    paint = BusinessUnit.objects.get(slug="paint-shop")
    tin = UnitOfMeasure.objects.get(code="tin")
    cat = Category.objects.create(business_unit=paint, name="Emulsion")
    prod = Product.objects.create(business_unit=paint, category=cat, name="Classic Emulsion 4L")
    variant = ProductVariant.objects.create(
        product=prod,
        business_unit=paint,
        sku="PNT-CE-4L",
        size_label="4L",
        uom=tin,
        buying_cost_kobo=300_000,   # ₦3,000 WAC
        retail_price_kobo=500_000,  # ₦5,000 retail
        wholesale_price_kobo=450_000,
        min_wholesale_qty=Decimal("5"),
    )
    StockBalance.objects.create(variant=variant, business_unit=paint)
    # Stock purchase is NOT an expense (100 tins @ ₦3,000)
    record_stock_movement(
        variant_id=variant.id,
        movement_type=MovementType.PURCHASE,
        qty_delta=Decimal("100"),
        unit_cost_kobo=300_000,
        update_wac=True,
    )
    owner = User.objects.create_owner("owner-rep@kwargana.test", "StrongPass!2026")
    cashier = User.objects.create_user(
        "cashier-rep@kwargana.test", "StrongPass!2026", full_name="Cashier", role=UserRole.CASHIER
    )
    UserBusinessUnitMembership.objects.create(user=cashier, business_unit=paint)
    return paint, variant, owner, cashier


@pytest.mark.django_db
def test_dashboard_csv_and_daily_report_totals_match_and_cashier_blocked():
    paint, variant, owner, cashier = _seed_reporting_fixture()
    exp_cat = ExpenseCategory.objects.create(business_unit=paint, name="Generator Fuel")

    # 1. Website sale: 2 tins @ 500,000 = 1,000,000 revenue, 600,000 COGS
    checkout = create_website_checkout(
        customer_name="Sadiq Ali",
        customer_phone="08031234567",
        delivery_address="12 Kano Road",
        delivery_state="Kano",
        delivery_area="Sabon Gari",
        items=[CheckoutItemInput(variant_id=variant.id, qty=Decimal("2"))],
    )
    order = checkout.orders[0]
    transition_order_status(order, "confirmed", actor=owner)
    transition_order_status(order, "packed", actor=owner)
    record_sale_payment(order, method=PaymentMethod.BANK_TRANSFER, amount_kobo=1_000_000, actor=owner)

    # 2. Operating expense: ₦1,500 (150,000 kobo)
    Expense.objects.create(
        business_unit=paint,
        category=exp_cat,
        amount_kobo=150_000,
        expense_date=datetime.now(LAGOS).date(),
        note="Fuel for shop generator",
        created_by=owner,
    )

    # Expected: Revenue=1,000,000; COGS=600,000; GP=400,000; Expenses=150,000; Net Profit=250,000
    # Stock purchase (30,000,000 kobo) is NOT double-counted as expense!
    o_client = APIClient()
    o_client.force_authenticate(user=owner)

    dash = o_client.get("/api/v1/dashboard/?range=today").json()["current"]
    assert dash["revenue_kobo"] == 1_000_000
    assert dash["cogs_kobo"] == 600_000
    assert dash["gross_profit_kobo"] == 400_000
    assert dash["expenses_kobo"] == 150_000
    assert dash["net_profit_kobo"] == 250_000

    # CSV report totals match dashboard 1:1
    csv_resp = o_client.get("/api/v1/reports/profit/?range=today&export=csv")
    assert csv_resp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(csv_resp.content.decode("utf-8"))))
    total_row = next(r for r in rows if r["business_unit"] == "TOTAL")
    assert int(total_row["revenue_kobo"]) == dash["revenue_kobo"]
    assert int(total_row["gross_profit_kobo"]) == dash["gross_profit_kobo"]
    assert int(total_row["expenses_kobo"]) == dash["expenses_kobo"]
    assert int(total_row["net_profit_kobo"]) == dash["net_profit_kobo"]

    # Cashier is blocked from dashboard, expenses, and reports
    c_client = APIClient()
    c_client.force_authenticate(user=cashier)
    for url in ["/api/v1/dashboard/", "/api/v1/expenses/", "/api/v1/reports/sales/", "/api/v1/reports/daily/"]:
        assert c_client.get(url).status_code == 403


@pytest.mark.django_db
def test_daily_cutoff_boundary_idempotency_and_late_offline_regeneration():
    paint, variant, owner, _ = _seed_reporting_fixture()
    mail.outbox.clear()

    # Sale 1 second BEFORE 21:00 WAT on Dec 30 -> belongs to Dec 30 report
    before_cutoff = datetime(2026, 12, 30, 20, 59, 59, tzinfo=LAGOS)
    process_pos_sale(
        business_unit_id=paint.id,
        items=[PosSaleLineInput(variant_id=variant.id, qty=Decimal("1"))],
        payment_method=PaymentMethod.CASH,
        actor=owner,
        client_uuid=uuid.uuid4(),
        is_offline_sale=True,
        offline_occurred_at=before_cutoff,
    )

    # Sale AT 21:00:00 WAT on Dec 30 -> belongs to Dec 31 report
    at_cutoff = datetime(2026, 12, 30, 21, 0, 0, tzinfo=LAGOS)
    process_pos_sale(
        business_unit_id=paint.id,
        items=[PosSaleLineInput(variant_id=variant.id, qty=Decimal("2"))],
        payment_method=PaymentMethod.CASH,
        actor=owner,
        client_uuid=uuid.uuid4(),
        is_offline_sale=True,
        offline_occurred_at=at_cutoff,
    )

    rep_30 = generate_and_send_daily_report(date(2026, 12, 30), render_pdf=False)
    rep_31 = generate_and_send_daily_report(date(2026, 12, 31), render_pdf=False)

    assert rep_30.summary_json["revenue_kobo"] == 500_000
    assert rep_31.summary_json["revenue_kobo"] == 1_000_000
    assert "₦5,000.00" in rep_30.pdf_html
    assert "₦10,000.00" in rep_31.pdf_html
    assert len(mail.outbox) == 2

    # Retrying Dec 30 report must NOT send a duplicate email
    generate_and_send_daily_report(date(2026, 12, 30), render_pdf=False)
    assert len(mail.outbox) == 2

    # Late offline POS sale arrives for Dec 30 window -> flags Dec 30 report as updated_needs_regen
    late_offline_time = datetime(2026, 12, 30, 15, 30, 0, tzinfo=LAGOS)
    process_pos_sale(
        business_unit_id=paint.id,
        items=[PosSaleLineInput(variant_id=variant.id, qty=Decimal("1"))],
        payment_method=PaymentMethod.CASH,
        actor=owner,
        client_uuid=uuid.uuid4(),
        is_offline_sale=True,
        offline_occurred_at=late_offline_time,
    )
    rep_30.refresh_from_db()
    assert rep_30.status == DailyReportStatus.UPDATED_NEEDS_REGEN

    # Regenerating increments version and includes the late sale (500,000 + 500,000 = 1,000,000)
    regen = generate_and_send_daily_report(date(2026, 12, 30), force_regenerate=True, render_pdf=False)
    assert regen.version == 2
    assert regen.summary_json["revenue_kobo"] == 1_000_000


@pytest.mark.django_db
def test_full_simulated_week_stock_reconciliation_and_refund_cogs():
    paint, variant, owner, _ = _seed_reporting_fixture()
    # Day 1: Purchase 20 more
    record_stock_movement(
        variant_id=variant.id, movement_type=MovementType.PURCHASE, qty_delta=Decimal("20"), unit_cost_kobo=300_000
    )
    # Day 2: POS sale 5 tins
    res = process_pos_sale(
        business_unit_id=paint.id,
        items=[PosSaleLineInput(variant_id=variant.id, qty=Decimal("5"))],
        payment_method=PaymentMethod.CASH,
        actor=owner,
        client_uuid=uuid.uuid4(),
    )
    # Day 3: Partial refund 1 tin returned to stock + 1 tin NOT returned to stock
    line = res.sale.lines.first()
    assert line is not None
    record_sale_refund(
        res.sale,
        lines=[
            RefundLineInput(
                sale_line_id=line.id,
                qty_refunded=Decimal("1"),
                refund_amount_kobo=450_000,
                return_to_stock=True,
            ),
            RefundLineInput(
                sale_line_id=line.id,
                qty_refunded=Decimal("1"),
                refund_amount_kobo=450_000,
                return_to_stock=False,
            ),
        ],
        method=PaymentMethod.CASH,
        reason="1 good return, 1 damaged",
        actor=owner,
    )
    # Day 4: Damage 2 tins
    record_stock_movement(
        variant_id=variant.id, movement_type=MovementType.DAMAGE, qty_delta=Decimal("-2"), reason="Leaking lid"
    )
    # Expected on_hand = 100 + 20 - 5 + 1 - 2 = 114
    assert StockBalance.objects.get(variant=variant).on_hand_qty == Decimal("114.000")
    rec = reconcile_stock()
    assert rec["is_reconciled"] is True
    assert rec["discrepancy_count"] == 0
