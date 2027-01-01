from __future__ import annotations

from html import escape
from typing import Any

from django.utils import timezone
from rest_framework.exceptions import APIException

from apps.business_units.models import SystemSetting
from apps.sales.models import Sale
from apps.sales.services import format_naira


def build_receipt_payload(sale: Sale, *, increment_print_count: bool = True) -> dict[str, Any]:
    """
    Build thermal receipt payload (58mm/80mm).
    First print has is_copy=False; every subsequent print is clearly marked COPY.
    """
    setting = SystemSetting.get_solo()
    is_copy = sale.receipt_print_count > 0
    if increment_print_count:
        sale.receipt_print_count += 1
        sale.save(update_fields=["receipt_print_count", "updated_at"])

    return {
        "business_name": setting.business_name,
        "business_unit_name": sale.business_unit.name,
        "contact_phone": setting.contact_phone,
        "physical_address": setting.physical_address,
        "receipt_number": sale.order_number,
        "is_copy": is_copy,
        "print_count": sale.receipt_print_count,
        "printed_at": timezone.localtime(sale.offline_occurred_at or sale.created_at).isoformat(),
        "customer_name": sale.customer_name or "Walk-in Customer",
        "payment_status": sale.payment_status,
        "subtotal_kobo": sale.subtotal_kobo,
        "discount_kobo": sale.discount_kobo,
        "tax_kobo": sale.tax_kobo,
        "delivery_fee_kobo": sale.delivery_fee_kobo,
        "total_kobo": sale.total_kobo,
        "footer_note": setting.invoice_footer_note,
        "lines": [
            {
                "name": line.product_name_snapshot,
                "variant_label": line.variant_label_snapshot,
                "sku": line.sku_snapshot,
                "qty": str(line.qty),
                "unit_price_kobo": line.unit_price_kobo,
                "line_total_kobo": line.line_total_kobo,
            }
            for line in sale.lines.all()
        ],
    }


def render_invoice_html(sale: Sale) -> str:
    setting = SystemSetting.get_solo()
    inv_no = sale.ensure_invoice_number()
    issued = timezone.localtime(sale.created_at).strftime("%d %b %Y, %H:%M WAT")

    rows_html = "\n".join(
        f"""
        <tr>
          <td>{escape(line.product_name_snapshot)} {escape(line.variant_label_snapshot)}<br/><small>{escape(line.sku_snapshot)}</small></td>
          <td class="num">{escape(str(line.qty))}</td>
          <td class="num">{escape(format_naira(line.unit_price_kobo))}</td>
          <td class="num">{escape(format_naira(line.line_total_kobo))}</td>
        </tr>
        """
        for line in sale.lines.all()
    )

    delivery_row = ""
    if sale.delivery_fee_kobo is not None:
        delivery_row = f"<tr><td colspan='3' class='num'>Delivery Fee</td><td class='num'>{escape(format_naira(sale.delivery_fee_kobo))}</td></tr>"

    tax_row = ""
    if sale.tax_kobo > 0:
        tax_row = f"<tr><td colspan='3' class='num'>{escape(setting.tax_label)} ({sale.tax_rate_bps / 100:.2f}%)</td><td class='num'>{escape(format_naira(sale.tax_kobo))}</td></tr>"

    discount_row = ""
    if sale.discount_kobo > 0:
        discount_row = f"<tr><td colspan='3' class='num'>Discount</td><td class='num'>-{escape(format_naira(sale.discount_kobo))}</td></tr>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Invoice {escape(inv_no)}</title>
  <style>
    @page {{ size: A4; margin: 18mm; }}
    body {{ font-family: "Noto Sans", "DejaVu Sans", sans-serif; color: #1c1917; font-size: 11pt; }}
    .header {{ display: flex; justify-content: space-between; border-bottom: 2px solid #b44c27; padding-bottom: 12px; margin-bottom: 18px; }}
    h1 {{ margin: 0; color: #b44c27; font-size: 18pt; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 16px; }}
    th, td {{ border-bottom: 1px solid #dfd6ca; padding: 8px; text-align: left; }}
    th {{ background: #f2ece3; }}
    .num {{ text-align: right; }}
    .total td {{ font-weight: bold; font-size: 12pt; border-top: 2px solid #1c1917; }}
    .footer {{ margin-top: 32px; font-size: 9pt; color: #57534e; }}
  </style>
</head>
<body>
  <div class="header">
    <div>
      <h1>{escape(setting.business_name)}</h1>
      <div>{escape(sale.business_unit.name)}</div>
      <div>{escape(setting.physical_address)}</div>
      <div>{escape(setting.contact_phone)} · {escape(setting.contact_email)}</div>
    </div>
    <div style="text-align:right">
      <strong>INVOICE</strong><br/>
      Invoice #: {escape(inv_no)}<br/>
      Order #: {escape(sale.order_number)}<br/>
      Date: {escape(issued)}<br/>
      Payment: <strong>{escape(sale.payment_status.upper().replace('_', ' '))}</strong>
    </div>
  </div>
  <div>
    <strong>Bill To:</strong> {escape(sale.customer_name or 'Walk-in Customer')}<br/>
    {escape(sale.customer_phone_e164)}<br/>
    {escape(sale.delivery_address)} {escape(sale.delivery_area)} {escape(sale.delivery_state)}
  </div>
  <table>
    <thead>
      <tr><th>Item</th><th class="num">Qty</th><th class="num">Unit Price</th><th class="num">Amount</th></tr>
    </thead>
    <tbody>
      {rows_html}
      <tr><td colspan="3" class="num">Subtotal</td><td class="num">{escape(format_naira(sale.subtotal_kobo))}</td></tr>
      {discount_row}
      {tax_row}
      {delivery_row}
      <tr class="total"><td colspan="3" class="num">Total (NGN)</td><td class="num">{escape(format_naira(sale.total_kobo))}</td></tr>
    </tbody>
  </table>
  <div class="footer">{escape(setting.invoice_footer_note)}</div>
</body>
</html>"""


class PdfUnavailable(APIException):
    status_code = 503
    default_detail = "PDF files cannot be made on this computer because Pango is not installed."
    default_code = "pdf_unavailable"


def render_html_to_pdf_bytes(html: str) -> bytes:
    """Render HTML to PDF using WeasyPrint."""
    try:
        import weasyprint
    except OSError as exc:  # Its text library, Pango, is not installed on this computer
        raise PdfUnavailable from exc

    pdf_bytes = weasyprint.HTML(string=html).write_pdf()
    assert pdf_bytes is not None
    return pdf_bytes
