from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db.models import Sum

from apps.core.utils import multiply_kobo
from apps.finance.engine import LAGOS_TZ
from apps.finance.models import Expense
from apps.inventory.models import MovementType, StockMovement
from apps.sales.models import Payment, Refund, RefundLine, SaleLine

MAX_DAILY_POINTS = 62


def choose_step(start_dt: datetime, end_dt: datetime) -> str:
    days = (end_dt - start_dt).days
    if days <= 1:
        return "hour"
    return "day" if days <= MAX_DAILY_POINTS else "month"


def _bucket(moment: datetime, step: str) -> datetime:
    local = moment.astimezone(LAGOS_TZ)
    if step == "hour":
        return local.replace(minute=0, second=0, microsecond=0)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight if step == "day" else midnight.replace(day=1)


def _next(bucket: datetime, step: str) -> datetime:
    if step == "hour":
        return bucket + timedelta(hours=1)
    if step == "day":
        return bucket + timedelta(days=1)
    return (bucket + timedelta(days=32)).replace(day=1)


def compute_series(
    *, start_dt: datetime, end_dt: datetime, unit_ids: set[UUID], step: str
) -> list[dict[str, Any]]:
    """
    The figures of `compute_period_metrics`, split over time by the same rules, so the points add
    up to its totals. Expenses have a date but no time, so hourly points carry no expenses or profit.
    """
    sales: dict[datetime, int] = defaultdict(int)
    costs: dict[datetime, int] = defaultdict(int)
    expenses: dict[datetime, int] = defaultdict(int)
    orders: dict[datetime, int] = defaultdict(int)
    in_window = {
        "business_unit_id__in": unit_ids,
        "recorded_at__gte": start_dt,
        "recorded_at__lt": end_dt,
    }

    first_paid: dict[UUID, datetime] = {}
    taxed: set[UUID] = set()
    for p in Payment.objects.select_related("sale").filter(**in_window):
        amount = p.amount_kobo
        if p.sale_id not in taxed and p.sale.tax_kobo > 0:
            taxed.add(p.sale_id)
            amount -= min(p.sale.tax_kobo, p.amount_kobo)
        sales[_bucket(p.recorded_at, step)] += amount
        first_paid[p.sale_id] = min(p.recorded_at, first_paid.get(p.sale_id, p.recorded_at))
    for r in Refund.objects.filter(**in_window):
        sales[_bucket(r.recorded_at, step)] -= r.total_refund_kobo

    # An order paid in parts counts once, when its first payment came in
    for paid_at in first_paid.values():
        orders[_bucket(paid_at, step)] += 1
    for line in SaleLine.objects.filter(sale_id__in=first_paid):
        costs[_bucket(first_paid[line.sale_id], step)] += multiply_kobo(line.unit_cost_kobo, line.qty)
    for rl in RefundLine.objects.select_related("refund").filter(
        refund__business_unit_id__in=unit_ids,
        refund__recorded_at__gte=start_dt,
        refund__recorded_at__lt=end_dt,
        return_to_stock=True,
    ):
        costs[_bucket(rl.refund.recorded_at, step)] -= multiply_kobo(rl.unit_cost_kobo, rl.qty_refunded)
    for mv in StockMovement.objects.filter(
        business_unit_id__in=unit_ids,
        created_at__gte=start_dt,
        created_at__lt=end_dt,
        movement_type__in=[MovementType.DAMAGE, MovementType.ADJUSTMENT],
        qty_delta__lt=Decimal("0"),
    ):
        costs[_bucket(mv.created_at, step)] += multiply_kobo(mv.unit_cost_kobo, abs(mv.qty_delta))

    for day, amount in _expenses(start_dt, end_dt, unit_ids).values_list("expense_date").annotate(
        total=Sum("amount_kobo")
    ).order_by():
        expenses[_bucket(datetime.combine(day, time.min, tzinfo=LAGOS_TZ), step)] += amount

    points = []
    bucket = _bucket(start_dt, step)
    while bucket < end_dt:
        known = step != "hour"
        points.append(
            {
                "start": bucket.isoformat(),
                "orders_count": orders[bucket],
                "sales_kobo": sales[bucket],
                "expenses_kobo": expenses[bucket] if known else None,
                "profit_kobo": sales[bucket] - costs[bucket] - expenses[bucket] if known else None,
            }
        )
        bucket = _next(bucket, step)
    return points


def _expenses(start_dt: datetime, end_dt: datetime, unit_ids: set[UUID]):
    first: date = start_dt.astimezone(LAGOS_TZ).date()
    last: date = (end_dt - timedelta(microseconds=1)).astimezone(LAGOS_TZ).date()
    return Expense.objects.filter(
        business_unit_id__in=unit_ids, expense_date__gte=first, expense_date__lte=last
    )


def expenses_by_category(
    *, start_dt: datetime, end_dt: datetime, unit_ids: set[UUID]
) -> list[dict[str, Any]]:
    rows = (
        _expenses(start_dt, end_dt, unit_ids)
        .values_list("category__name")
        .annotate(total=Sum("amount_kobo"))
        .order_by("-total")
    )
    return [{"name": name, "amount_kobo": total} for name, total in rows]


def sales_by_category(
    *, start_dt: datetime, end_dt: datetime, unit_ids: set[UUID]
) -> list[dict[str, Any]]:
    """What was sold in orders paid in this window, before refunds and delivery fees."""
    paid = Payment.objects.filter(
        business_unit_id__in=unit_ids, recorded_at__gte=start_dt, recorded_at__lt=end_dt
    ).values("sale_id")
    rows = (
        SaleLine.objects.filter(sale_id__in=paid)
        .values_list("variant__product__category__name")
        .annotate(total=Sum("line_total_kobo"))
        .order_by("-total")
    )
    return [{"name": name or "No category", "amount_kobo": total} for name, total in rows]
