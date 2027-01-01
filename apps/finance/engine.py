from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from django.db.models import Count, Sum

from apps.business_units.models import BusinessUnit
from apps.core.utils import multiply_kobo
from apps.finance.models import Expense
from apps.inventory.models import MovementType, StockBalance, StockMovement
from apps.sales.models import (
    OrderStatus,
    Payment,
    PaymentStatus,
    Refund,
    RefundLine,
    Sale,
    SaleLine,
)

LAGOS_TZ = ZoneInfo("Africa/Lagos")


def compute_period_metrics(
    *,
    start_dt: datetime,
    end_dt: datetime,
    unit_ids: set[UUID],
) -> dict[str, Any]:
    """
    Single source of truth for financial metrics used identically by Dashboard,
    CSV exports, PDF reports, and Daily 21:00 Africa/Lagos PDF reports.
    Window is half-open: [start_dt, end_dt).
    """
    start_local_date = start_dt.astimezone(LAGOS_TZ).date()
    # End date inclusive only if end_dt is not midnight; subtract 1 microsecond to get inclusive local date
    from datetime import timedelta

    end_local_date = (end_dt - timedelta(microseconds=1)).astimezone(LAGOS_TZ).date()

    payments_qs = Payment.objects.select_related("sale", "business_unit").filter(
        business_unit_id__in=unit_ids,
        recorded_at__gte=start_dt,
        recorded_at__lt=end_dt,
    )
    refunds_qs = Refund.objects.select_related("sale", "business_unit").filter(
        business_unit_id__in=unit_ids,
        recorded_at__gte=start_dt,
        recorded_at__lt=end_dt,
    )

    gross_payments_kobo = 0
    tax_collected_kobo = 0
    payment_methods: dict[str, int] = defaultdict(int)
    paid_sale_ids: set[UUID] = set()
    unit_revenue: dict[UUID, int] = defaultdict(int)
    unit_refunds: dict[UUID, int] = defaultdict(int)
    unit_cogs: dict[UUID, int] = defaultdict(int)
    unit_expenses: dict[UUID, int] = defaultdict(int)
    unit_losses: dict[UUID, int] = defaultdict(int)
    unit_orders: dict[UUID, set[UUID]] = defaultdict(set)

    # Track paid sales once for tax exclusion and COGS attribution
    sale_tax_counted: set[UUID] = set()
    for p in payments_qs:
        gross_payments_kobo += p.amount_kobo
        payment_methods[p.method] += p.amount_kobo
        paid_sale_ids.add(p.sale_id)
        unit_orders[p.business_unit_id].add(p.sale_id)

        net_part = p.amount_kobo
        if p.sale_id not in sale_tax_counted and p.sale.tax_kobo > 0:
            sale_tax_counted.add(p.sale_id)
            tax_part = min(p.sale.tax_kobo, p.amount_kobo)
            tax_collected_kobo += tax_part
            net_part -= tax_part
        unit_revenue[p.business_unit_id] += net_part

    refunds_total_kobo = 0
    for r in refunds_qs:
        refunds_total_kobo += r.total_refund_kobo
        unit_refunds[r.business_unit_id] += r.total_refund_kobo

    revenue_kobo = gross_payments_kobo - tax_collected_kobo - refunds_total_kobo

    # COGS for paid sales in period minus COGS of refunded lines returned to stock
    cogs_kobo = 0
    items_sold_map: dict[str, dict[str, Any]] = {}
    if paid_sale_ids:
        for sl in SaleLine.objects.select_related("sale").filter(sale_id__in=paid_sale_ids):
            line_cogs = multiply_kobo(sl.unit_cost_kobo, sl.qty)
            cogs_kobo += line_cogs
            unit_cogs[sl.sale.business_unit_id] += line_cogs

            bucket = items_sold_map.setdefault(
                sl.sku_snapshot,
                {
                    "sku": sl.sku_snapshot,
                    "product_name": f"{sl.product_name_snapshot} {sl.variant_label_snapshot}".strip(),
                    "qty_sold": Decimal("0.000"),
                    "revenue_kobo": 0,
                },
            )
            bucket["qty_sold"] += sl.qty
            bucket["revenue_kobo"] += sl.line_total_kobo

    for rl in RefundLine.objects.select_related("refund").filter(
        refund__business_unit_id__in=unit_ids,
        refund__recorded_at__gte=start_dt,
        refund__recorded_at__lt=end_dt,
        return_to_stock=True,
    ):
        reversed_cogs = multiply_kobo(rl.unit_cost_kobo, rl.qty_refunded)
        cogs_kobo -= reversed_cogs
        unit_cogs[rl.refund.business_unit_id] -= reversed_cogs

    gross_profit_kobo = revenue_kobo - cogs_kobo

    # Operating expenses (strictly finance.Expense, never stock purchases or farm WIP)
    expenses_qs = Expense.objects.filter(
        business_unit_id__in=unit_ids,
        expense_date__gte=start_local_date,
        expense_date__lte=end_local_date,
    )
    expenses_kobo = 0
    for row in expenses_qs.values("business_unit_id").annotate(total=Sum("amount_kobo")):
        amt = row["total"] or 0
        expenses_kobo += amt
        unit_expenses[row["business_unit_id"]] += amt

    # Inventory shrinkage / damage losses
    losses_kobo = 0
    for mv in StockMovement.objects.filter(
        business_unit_id__in=unit_ids,
        created_at__gte=start_dt,
        created_at__lt=end_dt,
        movement_type__in=[MovementType.DAMAGE, MovementType.ADJUSTMENT],
        qty_delta__lt=Decimal("0"),
    ):
        loss = multiply_kobo(mv.unit_cost_kobo, abs(mv.qty_delta))
        losses_kobo += loss
        unit_losses[mv.business_unit_id] += loss

    net_profit_kobo = gross_profit_kobo - expenses_kobo - losses_kobo

    orders_count = len(paid_sale_ids)
    average_sale_kobo = round(revenue_kobo / orders_count) if orders_count > 0 else 0

    best_sellers = sorted(
        [
            {
                "sku": v["sku"],
                "product_name": v["product_name"],
                "qty_sold": str(v["qty_sold"]),
                "revenue_kobo": v["revenue_kobo"],
            }
            for v in items_sold_map.values()
        ],
        key=lambda x: x["revenue_kobo"],
        reverse=True,
    )[:10]

    # Current stock value & low stock count across selected units
    stock_value_kobo = 0
    low_stock_count = 0
    for bal in StockBalance.objects.select_related("variant__product").filter(
        business_unit_id__in=unit_ids
    ):
        stock_value_kobo += multiply_kobo(bal.variant.buying_cost_kobo, max(bal.on_hand_qty, Decimal("0")))
        # Without a warning level (0), a size still counts once none are left
        if (
            bal.variant.is_active
            and bal.variant.product.is_active
            and bal.available_qty <= bal.variant.low_stock_threshold
        ):
            low_stock_count += 1

    # Unpaid active orders
    unpaid_agg = (
        Sale.objects.filter(
            business_unit_id__in=unit_ids,
            payment_status=PaymentStatus.UNPAID,
        )
        .exclude(status=OrderStatus.CANCELLED)
        .aggregate(total=Sum("total_kobo"), count=Count("id"))
    )
    unpaid_orders_count = unpaid_agg["count"] or 0
    unpaid_orders_total_kobo = unpaid_agg["total"] or 0

    units_by_id = {u.id: u.name for u in BusinessUnit.objects.filter(id__in=unit_ids)}
    by_unit = []
    for uid, uname in sorted(units_by_id.items(), key=lambda x: x[1]):
        u_rev = unit_revenue[uid] - unit_refunds[uid]
        u_cogs = unit_cogs[uid]
        u_gp = u_rev - u_cogs
        u_exp = unit_expenses[uid]
        u_loss = unit_losses[uid]
        by_unit.append(
            {
                "business_unit_id": str(uid),
                "business_unit_name": uname,
                "orders_count": len(unit_orders[uid]),
                "revenue_kobo": u_rev,
                "refunds_kobo": unit_refunds[uid],
                "cogs_kobo": u_cogs,
                "gross_profit_kobo": u_gp,
                "expenses_kobo": u_exp,
                "inventory_losses_kobo": u_loss,
                "net_profit_kobo": u_gp - u_exp - u_loss,
            }
        )

    return {
        "window_start": start_dt.isoformat(),
        "window_end": end_dt.isoformat(),
        "revenue_kobo": revenue_kobo,
        "refunds_kobo": refunds_total_kobo,
        "tax_collected_kobo": tax_collected_kobo,
        "cogs_kobo": cogs_kobo,
        "gross_profit_kobo": gross_profit_kobo,
        "expenses_kobo": expenses_kobo,
        "inventory_losses_kobo": losses_kobo,
        "net_profit_kobo": net_profit_kobo,
        "orders_count": orders_count,
        "average_sale_kobo": average_sale_kobo,
        "low_stock_count": low_stock_count,
        "stock_value_kobo": stock_value_kobo,
        "unpaid_orders_count": unpaid_orders_count,
        "unpaid_orders_total_kobo": unpaid_orders_total_kobo,
        "payment_methods": dict(payment_methods),
        "best_sellers": best_sellers,
        "by_business_unit": by_unit,
    }
