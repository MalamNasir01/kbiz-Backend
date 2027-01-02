from __future__ import annotations

import base64
import csv
import io
from datetime import date, datetime, time, timedelta
from html import escape
from typing import Any
from uuid import UUID

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User, UserRole
from apps.business_units.models import BusinessUnit, SystemSetting
from apps.crops.models import PlantingCycle
from apps.crops.services import compute_cycle_summary
from apps.finance.analysis import compute_series
from apps.finance.engine import LAGOS_TZ, compute_period_metrics
from apps.finance.models import Expense
from apps.inventory.models import StockBalance, StockMovement
from apps.poultry.models import FlockBatch
from apps.poultry.services import compute_flock_summary
from apps.reports.models import DailyReport, DailyReportStatus, EmailJob, EmailJobStatus
from apps.sales.documents import render_html_to_pdf_bytes
from apps.sales.services import format_naira


def resolve_period_window(
    range_name: str,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    now: datetime | None = None,
) -> tuple[datetime, datetime, datetime, datetime]:
    """
    Resolve (start_dt, end_dt, prev_start_dt, prev_end_dt) in Africa/Lagos timezone.
    Half-open intervals [start, end).
    """
    current = (now or timezone.now()).astimezone(LAGOS_TZ)
    today = current.date()

    if range_name == "custom" and date_from and date_to:
        start_local = datetime.combine(date_from, time.min, tzinfo=LAGOS_TZ)
        end_local = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=LAGOS_TZ)
    elif range_name == "week":
        week_start = today - timedelta(days=today.weekday())
        start_local = datetime.combine(week_start, time.min, tzinfo=LAGOS_TZ)
        end_local = datetime.combine(today + timedelta(days=1), time.min, tzinfo=LAGOS_TZ)
    elif range_name == "month":
        month_start = today.replace(day=1)
        start_local = datetime.combine(month_start, time.min, tzinfo=LAGOS_TZ)
        end_local = datetime.combine(today + timedelta(days=1), time.min, tzinfo=LAGOS_TZ)
    elif range_name == "year":
        year_start = today.replace(month=1, day=1)
        start_local = datetime.combine(year_start, time.min, tzinfo=LAGOS_TZ)
        end_local = datetime.combine(today + timedelta(days=1), time.min, tzinfo=LAGOS_TZ)
    else:  # today
        start_local = datetime.combine(today, time.min, tzinfo=LAGOS_TZ)
        end_local = datetime.combine(today + timedelta(days=1), time.min, tzinfo=LAGOS_TZ)

    duration = end_local - start_local
    prev_end = start_local
    prev_start = prev_end - duration
    return start_local, end_local, prev_start, prev_end


def compute_daily_cutoff_window(
    report_date: date, cutoff_time: time | None = None
) -> tuple[datetime, datetime]:
    """
    Compute the exact 24-hour window ending at `cutoff_time` (default 21:00 Africa/Lagos)
    on `report_date`: [prev_day @ cutoff_time, report_date @ cutoff_time).
    """
    setting = SystemSetting.get_solo()
    t = cutoff_time or setting.daily_report_time
    end_dt = datetime.combine(report_date, t, tzinfo=LAGOS_TZ)
    start_dt = end_dt - timedelta(hours=24)
    return start_dt, end_dt


def render_daily_report_html(
    *,
    report_date: date,
    window_start: datetime,
    window_end: datetime,
    summary: dict[str, Any],
    version: int = 1,
) -> str:
    setting = SystemSetting.get_solo()
    ws = window_start.astimezone(LAGOS_TZ).strftime("%d %b %Y %H:%M WAT")
    we = window_end.astimezone(LAGOS_TZ).strftime("%d %b %Y %H:%M WAT")

    unit_rows = "\n".join(
        f"""
        <tr>
          <td>{escape(u['business_unit_name'])}</td>
          <td class="num">{u['orders_count']}</td>
          <td class="num">{escape(format_naira(u['revenue_kobo']))}</td>
          <td class="num">{escape(format_naira(u['refunds_kobo']))}</td>
          <td class="num">{escape(format_naira(u['gross_profit_kobo']))}</td>
          <td class="num">{escape(format_naira(u['expenses_kobo']))}</td>
          <td class="num"><strong>{escape(format_naira(u['net_profit_kobo']))}</strong></td>
        </tr>
        """
        for u in summary["by_business_unit"]
    )

    items_rows = "\n".join(
        f"<tr><td>{escape(i['sku'])}</td><td>{escape(i['product_name'])}</td>"
        f"<td class='num'>{escape(i['qty_sold'])}</td><td class='num'>{escape(format_naira(i['revenue_kobo']))}</td></tr>"
        for i in summary["best_sellers"]
    ) or "<tr><td colspan='4'>No paid sales in this window.</td></tr>"

    pm_rows = "\n".join(
        f"<tr><td>{escape(method.replace('_', ' ').title())}</td><td class='num'>{escape(format_naira(amount))}</td></tr>"
        for method, amount in summary["payment_methods"].items()
    ) or "<tr><td colspan='2'>No payments recorded.</td></tr>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Daily Business Report — {report_date}</title>
  <style>
    @page {{ size: A4; margin: 16mm; }}
    body {{ font-family: "Noto Sans", "DejaVu Sans", sans-serif; color: #1c1917; font-size: 10pt; }}
    h1 {{ margin: 0; color: #b44c27; font-size: 16pt; }}
    h2 {{ margin: 18px 0 8px; color: #215732; font-size: 12pt; border-bottom: 1px solid #dfd6ca; padding-bottom: 4px; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 8px; }}
    th, td {{ border-bottom: 1px solid #dfd6ca; padding: 6px 8px; text-align: left; }}
    th {{ background: #f2ece3; }}
    .num {{ text-align: right; }}
    .kpis {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin: 12px 0; }}
    .kpi {{ border: 1px solid #dfd6ca; padding: 8px; background: #f8f5f0; }}
  </style>
</head>
<body>
  <h1>{escape(setting.business_name)} — Daily Business Report (v{version})</h1>
  <div>Period: {escape(ws)} to {escape(we)}</div>

  <div class="kpis">
    <div class="kpi"><div>Revenue</div><strong>{escape(format_naira(summary['revenue_kobo']))}</strong></div>
    <div class="kpi"><div>Gross Profit</div><strong>{escape(format_naira(summary['gross_profit_kobo']))}</strong></div>
    <div class="kpi"><div>Expenses</div><strong>{escape(format_naira(summary['expenses_kobo']))}</strong></div>
    <div class="kpi"><div>Net Profit</div><strong>{escape(format_naira(summary['net_profit_kobo']))}</strong></div>
  </div>

  <div>
    Refunds: {escape(format_naira(summary['refunds_kobo']))} ·
    Inventory Losses: {escape(format_naira(summary['inventory_losses_kobo']))} ·
    Unpaid Orders: {summary['unpaid_orders_count']} ({escape(format_naira(summary['unpaid_orders_total_kobo']))})
  </div>

  <h2>Totals by Business Unit</h2>
  <table>
    <thead><tr><th>Unit</th><th class="num">Orders</th><th class="num">Revenue</th><th class="num">Refunds</th><th class="num">Gross Profit</th><th class="num">Expenses</th><th class="num">Net Profit</th></tr></thead>
    <tbody>{unit_rows}</tbody>
  </table>

  <h2>Payment Methods</h2>
  <table>
    <thead><tr><th>Method</th><th class="num">Amount</th></tr></thead>
    <tbody>{pm_rows}</tbody>
  </table>

  <h2>Items Sold</h2>
  <table>
    <thead><tr><th>SKU</th><th>Product</th><th class="num">Qty</th><th class="num">Sales</th></tr></thead>
    <tbody>{items_rows}</tbody>
  </table>
</body>
</html>"""


def _daily_report_recipients() -> list[str]:
    setting = SystemSetting.get_solo()
    configured = [e for e in (setting.daily_report_recipients or []) if isinstance(e, str) and "@" in e]
    if configured:
        return sorted(set(configured))
    return sorted(
        User.objects.filter(role=UserRole.OWNER, is_active=True)
        .exclude(email="")
        .values_list("email", flat=True)
    )


def generate_and_send_daily_report(
    report_date: date,
    *,
    force_regenerate: bool = False,
    send_email: bool = True,
    render_pdf: bool = True,
) -> DailyReport:
    """
    Generate (or regenerate) the Daily PDF report for `report_date` ending at the configured
    Africa/Lagos cut-off time. Retries NEVER send duplicate emails unless explicitly resent.
    """
    window_start, window_end = compute_daily_cutoff_window(report_date)
    all_unit_ids = set(BusinessUnit.objects.values_list("id", flat=True))
    recipients = _daily_report_recipients()

    with transaction.atomic():
        report, created = DailyReport.objects.select_for_update().get_or_create(
            window_start=window_start,
            window_end=window_end,
            defaults={
                "report_date": report_date,
                "status": DailyReportStatus.PENDING,
                "recipients_json": recipients,
            },
        )
        # Idempotency guard: if already sent and not forcing regeneration, never send duplicate
        if not created and not force_regenerate and report.status == DailyReportStatus.SENT:
            return report

        if not created and force_regenerate:
            report.version += 1

        summary = compute_period_metrics(
            start_dt=window_start,
            end_dt=window_end,
            unit_ids=all_unit_ids,
        )
        html = render_daily_report_html(
            report_date=report_date,
            window_start=window_start,
            window_end=window_end,
            summary=summary,
            version=report.version,
        )
        report.summary_json = summary
        report.pdf_html = html
        report.recipients_json = recipients
        report.status = DailyReportStatus.GENERATED
        report.last_error = ""
        report.save()

    if send_email and recipients:
        deliver_daily_report_email(report, render_pdf=render_pdf)
        report.refresh_from_db()

    return report


def deliver_daily_report_email(report: DailyReport, *, render_pdf: bool = True) -> DailyReport:
    recipients = report.recipients_json or _daily_report_recipients()
    if not recipients:
        return report

    subject = f"Kwargana Biz Enterprise — Daily Report ({report.report_date}, v{report.version})"
    summary = report.summary_json
    body = (
        f"Daily Business Report for {report.report_date} (v{report.version})\n\n"
        f"Revenue: {format_naira(summary.get('revenue_kobo', 0))}\n"
        f"Gross Profit: {format_naira(summary.get('gross_profit_kobo', 0))}\n"
        f"Expenses: {format_naira(summary.get('expenses_kobo', 0))}\n"
        f"Net Profit: {format_naira(summary.get('net_profit_kobo', 0))}\n"
    )
    try:
        msg = EmailMessage(
            subject=subject,
            body=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=recipients,
        )
        if render_pdf:
            try:
                pdf_bytes = render_html_to_pdf_bytes(report.pdf_html)
                msg.attach(f"kwargana-daily-{report.report_date}-v{report.version}.pdf", pdf_bytes, "application/pdf")
            except OSError:
                # Fallback HTML attachment only when local dev OS lacks native Pango/Cairo libs
                msg.attach(
                    f"kwargana-daily-{report.report_date}-v{report.version}.html",
                    report.pdf_html.encode("utf-8"),
                    "text/html",
                )
        msg.send(fail_silently=False)
        report.status = DailyReportStatus.SENT
        report.sent_at = timezone.now()
        report.last_error = ""
        report.save(update_fields=["status", "sent_at", "last_error", "updated_at"])
    except Exception as exc:
        report.status = DailyReportStatus.FAILED
        report.last_error = str(exc)[:1000]
        report.save(update_fields=["status", "last_error", "updated_at"])
    return report


def mark_affected_daily_reports_stale(occurred_at: datetime) -> int:
    """When a late offline POS sale syncs, flag any covering past DailyReport for regeneration."""
    return DailyReport.objects.filter(
        window_start__lte=occurred_at,
        window_end__gt=occurred_at,
    ).update(status=DailyReportStatus.UPDATED_NEEDS_REGEN, updated_at=timezone.now())


def process_queued_emails() -> int:
    sent = 0
    for job in EmailJob.objects.filter(status=EmailJobStatus.QUEUED).order_by("created_at")[:50]:
        try:
            msg = EmailMessage(
                subject=job.subject,
                body=job.body_text,
                from_email=settings.DEFAULT_FROM_EMAIL,
                to=job.to_emails,
            )
            if job.attachment_filename and job.attachment_b64:
                msg.attach(
                    job.attachment_filename,
                    base64.b64decode(job.attachment_b64),
                    job.attachment_content_type or "application/octet-stream",
                )
            msg.send(fail_silently=False)
            job.status = EmailJobStatus.SENT
            job.attempts += 1
            job.sent_at = timezone.now()
            job.last_error = ""
            job.save(update_fields=["status", "attempts", "sent_at", "last_error"])
            sent += 1
        except Exception as exc:
            job.status = EmailJobStatus.FAILED
            job.attempts += 1
            job.last_error = str(exc)[:1000]
            job.save(update_fields=["status", "attempts", "last_error"])
    return sent


def build_report_data(
    report_type: str,
    *,
    start_dt: datetime,
    end_dt: datetime,
    unit_ids: set[UUID],
) -> tuple[list[str], list[list[Any]], dict[str, Any]]:
    """Build consistent tabular rows & summary dict for JSON, CSV, and PDF report exports."""
    metrics = compute_period_metrics(start_dt=start_dt, end_dt=end_dt, unit_ids=unit_ids)

    if report_type in {"sales", "profit"}:
        headers = [
            "business_unit",
            "orders_count",
            "revenue_kobo",
            "refunds_kobo",
            "cogs_kobo",
            "gross_profit_kobo",
            "expenses_kobo",
            "inventory_losses_kobo",
            "net_profit_kobo",
        ]
        rows = [
            [
                u["business_unit_name"],
                u["orders_count"],
                u["revenue_kobo"],
                u["refunds_kobo"],
                u["cogs_kobo"],
                u["gross_profit_kobo"],
                u["expenses_kobo"],
                u["inventory_losses_kobo"],
                u["net_profit_kobo"],
            ]
            for u in metrics["by_business_unit"]
        ]
        rows.append(
            [
                "TOTAL",
                metrics["orders_count"],
                metrics["revenue_kobo"],
                metrics["refunds_kobo"],
                metrics["cogs_kobo"],
                metrics["gross_profit_kobo"],
                metrics["expenses_kobo"],
                metrics["inventory_losses_kobo"],
                metrics["net_profit_kobo"],
            ]
        )
        return headers, rows, metrics

    if report_type == "days":
        points = compute_series(start_dt=start_dt, end_dt=end_dt, unit_ids=unit_ids, step="day")
        headers = ["date", "orders_count", "sales_kobo", "expenses_kobo", "profit_kobo"]
        rows = [
            [
                p["start"][:10],
                p["orders_count"],
                p["sales_kobo"],
                p["expenses_kobo"],
                p["profit_kobo"],
            ]
            for p in points
        ]
        return headers, rows, metrics

    if report_type == "expenses":
        start_d = start_dt.astimezone(LAGOS_TZ).date()
        end_d = (end_dt - timedelta(microseconds=1)).astimezone(LAGOS_TZ).date()
        headers = ["date", "business_unit", "category", "amount_kobo", "note"]
        rows = [
            [str(e.expense_date), e.business_unit.name, e.category.name, e.amount_kobo, e.note]
            for e in Expense.objects.select_related("business_unit", "category").filter(
                business_unit_id__in=unit_ids, expense_date__gte=start_d, expense_date__lte=end_d
            )
        ]
        return headers, rows, metrics

    if report_type == "stock":
        headers = ["business_unit", "sku", "product", "on_hand", "reserved", "available", "wac_kobo"]
        rows = [
            [
                b.business_unit.name,
                b.variant.sku,
                b.variant.product.name,
                str(b.on_hand_qty),
                str(b.reserved_qty),
                str(b.available_qty),
                b.variant.buying_cost_kobo,
            ]
            for b in StockBalance.objects.select_related("business_unit", "variant", "variant__product")
            .filter(business_unit_id__in=unit_ids)
            .order_by("business_unit__name", "variant__sku")
        ]
        return headers, rows, metrics

    if report_type == "movements":
        headers = ["created_at", "business_unit", "sku", "movement_type", "qty_delta", "unit_cost_kobo", "reason"]
        rows = [
            [
                m.created_at.isoformat(),
                m.business_unit.name,
                m.variant.sku,
                m.movement_type,
                str(m.qty_delta),
                m.unit_cost_kobo,
                m.reason,
            ]
            for m in StockMovement.objects.select_related("business_unit", "variant").filter(
                business_unit_id__in=unit_ids, created_at__gte=start_dt, created_at__lt=end_dt
            )
        ]
        return headers, rows, metrics

    if report_type == "poultry":
        headers = [
            "batch_code",
            "starting_count",
            "live_bird_count",
            "mortality_rate_pct",
            "feed_used",
            "good_eggs",
            "total_cost_kobo",
            "profit_kobo",
        ]
        rows = []
        for batch in FlockBatch.objects.filter(business_unit_id__in=unit_ids):
            s = compute_flock_summary(batch, include_financials=True)
            rows.append(
                [
                    s["batch_code"],
                    s["starting_count"],
                    s["live_bird_count"],
                    s["mortality_rate_pct"],
                    s["total_feed_used_qty"],
                    s["total_good_eggs"],
                    s["total_cost_kobo"],
                    s["profit_kobo"],
                ]
            )
        return headers, rows, metrics

    if report_type == "crops":
        headers = [
            "cycle_code",
            "crop_name",
            "area_planted",
            "harvested_qty",
            "loss_qty",
            "yield_per_area",
            "total_cost_kobo",
            "profit_kobo",
        ]
        rows = []
        for cycle in PlantingCycle.objects.filter(business_unit_id__in=unit_ids):
            s = compute_cycle_summary(cycle, include_financials=True)
            rows.append(
                [
                    s["cycle_code"],
                    s["crop_name"],
                    s["area_planted"],
                    s["total_harvested_qty"],
                    s["total_loss_qty"],
                    s["yield_per_area"],
                    s["total_cost_kobo"],
                    s["profit_kobo"],
                ]
            )
        return headers, rows, metrics

    raise ValueError(f"Unsupported report type: {report_type}")


def render_csv_report(headers: list[str], rows: list[list[Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    return buf.getvalue()


def render_table_report_html(title: str, headers: list[str], rows: list[list[Any]]) -> str:
    th = "".join(f"<th>{escape(str(h))}</th>" for h in headers)
    body_rows = "\n".join(
        "<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in row) + "</tr>" for row in rows
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>{escape(title)}</title>
  <style>
    @page {{ size: A4 landscape; margin: 14mm; }}
    body {{ font-family: "Noto Sans", "DejaVu Sans", sans-serif; font-size: 9pt; color: #1c1917; }}
    h1 {{ color: #b44c27; font-size: 14pt; }}
    table {{ width: 100%; border-collapse: collapse; }}
    th, td {{ border-bottom: 1px solid #dfd6ca; padding: 5px; text-align: left; }}
    th {{ background: #f2ece3; }}
  </style>
</head>
<body>
  <h1>Kwargana Biz Enterprise — {escape(title)}</h1>
  <table><thead><tr>{th}</tr></thead><tbody>{body_rows}</tbody></table>
</body>
</html>"""
