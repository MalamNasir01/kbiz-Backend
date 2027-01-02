from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.audit.models import AuditLog
from apps.finance.models import Expense, ExpenseCategory
from apps.inventory.models import MovementType
from apps.inventory.services import record_stock_movement
from apps.pos.services import PosSaleLineInput, process_pos_sale
from apps.sales.models import PaymentMethod
from apps.sales.services import RefundLineInput, record_sale_refund
from tests.test_phase7_reports import LAGOS, _seed_reporting_fixture


def _client(user: User) -> APIClient:
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.fixture
def shop(db):
    paint, variant, owner, cashier = _seed_reporting_fixture()

    def sell(when: datetime, qty: str, method=PaymentMethod.CASH):
        return process_pos_sale(
            business_unit_id=paint.id,
            items=[PosSaleLineInput(variant_id=variant.id, qty=Decimal(qty))],
            payment_method=method,
            actor=owner,
            client_uuid=uuid.uuid4(),
            is_offline_sale=True,
            offline_occurred_at=when,
        )

    sell(datetime(2026, 11, 3, 0, 30, tzinfo=LAGOS), "1")  # Still 2 November in UTC
    sell(datetime(2026, 11, 3, 14, 10, tzinfo=LAGOS), "2", PaymentMethod.BANK_TRANSFER)
    sell(datetime(2026, 11, 5, 9, 0, tzinfo=LAGOS), "1")
    fuel = ExpenseCategory.objects.create(business_unit=paint, name="Fuel")
    Expense.objects.create(
        business_unit=paint, category=fuel, amount_kobo=150_000, expense_date=date(2026, 11, 5), created_by=owner
    )
    return paint, variant, owner, cashier, sell


def test_daily_points_follow_lagos_days_and_profit(shop):
    paint, _, owner, *_ = shop
    body = _client(owner).get(
        f"/api/v1/analysis/?range=custom&from=2026-11-02&to=2026-11-05&business_unit={paint.id}"
    ).json()
    assert body["step"] == "day"
    assert [p["start"][:10] for p in body["points"]] == [f"2026-11-0{d}" for d in (2, 3, 4, 5)]
    assert [p["sales_kobo"] for p in body["points"]] == [0, 1_500_000, 0, 500_000]
    assert [p["orders_count"] for p in body["points"]] == [0, 2, 0, 1]
    # 3 November: 3 x (5,000 - 3,000). 5 November: 2,000 less 1,500 of fuel.
    assert [p["profit_kobo"] for p in body["points"]] == [0, 600_000, 0, 50_000]
    assert body["sales_by_category"] == [{"name": "Emulsion", "amount_kobo": 2_000_000}]
    assert body["expenses_by_category"] == [{"name": "Fuel", "amount_kobo": 150_000}]
    assert body["summary"]["payment_methods"] == {"cash": 1_000_000, "bank_transfer": 1_000_000}


def test_points_always_add_up_to_the_report_totals(shop):
    paint, variant, owner, _, sell = shop
    now = datetime.now(LAGOS)
    sale = sell(now, "3").sale
    record_sale_refund(
        sale,
        method=PaymentMethod.CASH,
        reason="Wrong colour",
        lines=[
            RefundLineInput(
                sale_line_id=sale.lines.get().id,
                qty_refunded=Decimal("1"),
                refund_amount_kobo=500_000,
                return_to_stock=True,
            )
        ],
        actor=owner,
    )
    record_stock_movement(
        variant_id=variant.id, movement_type=MovementType.DAMAGE, qty_delta=Decimal("-2"), reason="Dropped"
    )
    client = _client(owner)
    today = now.date()
    for start, step in ((today, "hour"), (date(2026, 11, 1), None), (date(2025, 1, 1), "month")):
        query = f"range=custom&from={start}&to={today}&business_unit={paint.id}"
        body = client.get(f"/api/v1/analysis/?{query}").json()
        assert step in (None, body["step"])
        total = body["summary"]
        points = body["points"]
        assert sum(p["sales_kobo"] for p in points) == total["revenue_kobo"]
        assert sum(p["orders_count"] for p in points) == total["orders_count"]
        if body["step"] == "hour":
            assert len(points) == 24
            assert all(p["profit_kobo"] is None for p in points)
        else:
            assert sum(p["expenses_kobo"] for p in points) == total["expenses_kobo"]
            assert sum(p["profit_kobo"] for p in points) == total["net_profit_kobo"]


def test_day_by_day_report_and_bad_dates(shop):
    paint, _, owner, cashier, _ = shop
    client = _client(owner)
    query = f"range=custom&from=2026-11-03&to=2026-11-05&business_unit={paint.id}"
    report = client.get(f"/api/v1/reports/days/?{query}").json()
    assert report["rows"][0] == ["2026-11-03", 2, 1_500_000, 0, 600_000]
    assert len(report["rows"]) == 3
    assert b"2026-11-05,1,500000,150000,50000" in client.get(f"/api/v1/reports/days/?{query}&export=csv").content

    for bad in ("", "&from=2026-11-05", "&from=2026-11-05&to=2026-11-03", "&from=1990-01-01&to=2026-11-03"):
        assert client.get(f"/api/v1/analysis/?range=custom{bad}").status_code == 400
    assert _client(cashier).get("/api/v1/analysis/").status_code == 403


def test_audit_log_by_day_with_names(shop):
    _, _, owner, *_ = shop
    # 23:30 UTC on 1 November is already 2 November in Lagos
    with patch("django.utils.timezone.now", return_value=datetime.fromisoformat("2026-11-01T23:30:00+00:00")):
        entry = AuditLog.objects.create(
            actor=owner, actor_role="owner", action="settings.updated", entity_type="SystemSetting"
        )
    client = _client(owner)
    url = "/api/v1/audit-logs/?entity_type=SystemSetting"
    found = client.get(f"{url}&date_from=2026-11-02&date_to=2026-11-02").json()
    assert [row["id"] for row in found["results"]] == [str(entry.pk)]
    assert found["results"][0]["actor_name"] == owner.full_name
    assert client.get(f"{url}&date_to=2026-11-01").json()["count"] == 0


def test_sales_and_expense_changes_are_in_the_audit_log(shop):
    paint, variant, owner, *_ = shop
    made = AuditLog.objects.filter(action="pos.sale_made")
    assert made.count() == 3
    newest = made.first()
    assert newest is not None and newest.after_data is not None
    assert newest.after_data["items"] == "1 x Classic Emulsion 4L 4L"
    assert newest.after_data["total_kobo"] == 500_000

    client = _client(owner)
    expense = Expense.objects.get()
    assert client.patch(f"/api/v1/expenses/{expense.id}/", {"amount_kobo": 90_000}, format="json").status_code == 200
    changed = AuditLog.objects.get(action="expense.updated")
    assert changed.before_data is not None and changed.after_data is not None
    assert (changed.before_data["amount_kobo"], changed.after_data["amount_kobo"]) == (150_000, 90_000)
    assert client.delete(f"/api/v1/expenses/{expense.id}/").status_code == 204
    assert AuditLog.objects.get(action="expense.deleted").after_data["category"] == "Fuel"

    price = client.patch(f"/api/v1/variants/{variant.id}/", {"retail_price_kobo": 600_000}, format="json")
    assert price.status_code == 200
    entry = AuditLog.objects.get(action="variant.price_updated")
    assert entry.after_data["item"] == "Classic Emulsion 4L 4L"
