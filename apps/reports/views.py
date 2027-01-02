from __future__ import annotations

from datetime import date
from typing import cast
from uuid import UUID

from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.accounts.permissions import (
    IsOwner,
    IsOwnerOrManager,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.finance.analysis import (
    choose_step,
    compute_series,
    expenses_by_category,
    sales_by_category,
)
from apps.finance.engine import compute_period_metrics
from apps.reports.models import DailyReport
from apps.reports.serializers import (
    AnalysisResponseSerializer,
    DailyReportSerializer,
    DashboardResponseSerializer,
    ReportJsonResponseSerializer,
)
from apps.reports.services import (
    build_report_data,
    deliver_daily_report_email,
    generate_and_send_daily_report,
    render_csv_report,
    render_table_report_html,
    resolve_period_window,
)
from apps.sales.documents import render_html_to_pdf_bytes

VALID_REPORT_TYPES = {"days", "sales", "profit", "expenses", "stock", "movements", "poultry", "crops"}

MAX_CUSTOM_DAYS = 5 * 366


def _resolve_units_and_window(request: Request):
    user = cast(User, request.user)
    unit_param = request.query_params.get("business_unit")
    if unit_param and unit_param != "all":
        try:
            uid = UUID(unit_param)
        except ValueError as exc:
            raise ValidationError({"business_unit": "Invalid business_unit UUID."}) from exc
        assert_unit_access(user, uid)
        unit_ids = {uid}
    else:
        unit_ids = accessible_unit_ids(user)

    range_name = request.query_params.get("range", "today")
    raw_from = request.query_params.get("from")
    raw_to = request.query_params.get("to")
    try:
        d_from = date.fromisoformat(raw_from) if raw_from else None
        d_to = date.fromisoformat(raw_to) if raw_to else None
    except ValueError as exc:
        raise ValidationError({"detail": "Invalid date format; expected YYYY-MM-DD."}) from exc
    if range_name == "custom":
        if not d_from or not d_to:
            raise ValidationError({"detail": "Choose both a first and a last day."})
        if d_from > d_to:
            raise ValidationError({"detail": "The first day must come before the last day."})
        if d_from.year < 2000 or d_to.year > 2100 or (d_to - d_from).days > MAX_CUSTOM_DAYS:
            raise ValidationError({"detail": "Choose dates no more than 5 years apart."})
    start_dt, end_dt, prev_start, prev_end = resolve_period_window(
        range_name, date_from=d_from, date_to=d_to
    )
    return unit_ids, range_name, start_dt, end_dt, prev_start, prev_end


class DashboardView(APIView):
    permission_classes = [IsOwnerOrManager]

    @extend_schema(
        parameters=[
            OpenApiParameter("range", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
            OpenApiParameter("from", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
            OpenApiParameter("to", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
            OpenApiParameter("business_unit", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        ],
        responses={200: DashboardResponseSerializer},
        tags=["Reports"],
    )
    def get(self, request: Request) -> Response:
        unit_ids, range_name, start_dt, end_dt, prev_start, prev_end = _resolve_units_and_window(
            request
        )
        current = compute_period_metrics(start_dt=start_dt, end_dt=end_dt, unit_ids=unit_ids)
        previous = compute_period_metrics(start_dt=prev_start, end_dt=prev_end, unit_ids=unit_ids)
        return Response({"range": range_name, "current": current, "previous": previous})


class AnalysisView(APIView):
    """Figures for the charts. They follow the same rules as the dashboard and reports."""

    permission_classes = [IsOwnerOrManager]

    @extend_schema(
        parameters=[
            OpenApiParameter("range", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
            OpenApiParameter("from", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
            OpenApiParameter("to", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
            OpenApiParameter("business_unit", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        ],
        responses={200: AnalysisResponseSerializer},
        tags=["Reports"],
    )
    def get(self, request: Request) -> Response:
        unit_ids, _, start_dt, end_dt, _, _ = _resolve_units_and_window(request)
        step = choose_step(start_dt, end_dt)
        return Response(
            {
                "step": step,
                "points": compute_series(
                    start_dt=start_dt, end_dt=end_dt, unit_ids=unit_ids, step=step
                ),
                "sales_by_category": sales_by_category(
                    start_dt=start_dt, end_dt=end_dt, unit_ids=unit_ids
                ),
                "expenses_by_category": expenses_by_category(
                    start_dt=start_dt, end_dt=end_dt, unit_ids=unit_ids
                ),
                "summary": compute_period_metrics(
                    start_dt=start_dt, end_dt=end_dt, unit_ids=unit_ids
                ),
            }
        )


class ReportExportView(APIView):
    permission_classes = [IsOwnerOrManager]

    @extend_schema(
        parameters=[
            OpenApiParameter("range", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
            OpenApiParameter("from", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
            OpenApiParameter("to", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
            OpenApiParameter("business_unit", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
            OpenApiParameter("export", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        ],
        responses={200: ReportJsonResponseSerializer},
        tags=["Reports"],
    )
    def get(self, request: Request, report_type: str) -> Response | HttpResponse:
        if report_type not in VALID_REPORT_TYPES:
            raise ValidationError({"detail": f"Unknown report type '{report_type}'."})

        unit_ids, _, start_dt, end_dt, _, _ = _resolve_units_and_window(request)
        headers, rows, summary = build_report_data(
            report_type, start_dt=start_dt, end_dt=end_dt, unit_ids=unit_ids
        )
        export_fmt = request.query_params.get("export", "json").lower()

        if export_fmt == "csv":
            csv_body = render_csv_report(headers, rows)
            resp = HttpResponse(csv_body, content_type="text/csv; charset=utf-8")
            resp["Content-Disposition"] = f'attachment; filename="kwargana-{report_type}.csv"'
            return resp

        if export_fmt == "pdf":
            html = render_table_report_html(f"{report_type.title()} Report", headers, rows)
            pdf_bytes = render_html_to_pdf_bytes(html)
            resp = HttpResponse(pdf_bytes, content_type="application/pdf")
            resp["Content-Disposition"] = f'inline; filename="kwargana-{report_type}.pdf"'
            return resp

        return Response(
            {
                "report_type": report_type,
                "headers": headers,
                "rows": rows,
                "summary": summary,
            }
        )


class DailyReportListView(generics.ListAPIView):
    permission_classes = [IsOwner]
    serializer_class = DailyReportSerializer
    queryset = DailyReport.objects.all()


class DailyReportPdfView(APIView):
    permission_classes = [IsOwner]

    @extend_schema(responses={200: OpenApiTypes.BINARY}, tags=["Reports"])
    def get(self, request: Request, pk: UUID) -> HttpResponse:
        report = DailyReport.objects.filter(id=pk).first()
        if not report:
            return HttpResponse("Not found", status=status.HTTP_404_NOT_FOUND)
        pdf_bytes = render_html_to_pdf_bytes(report.pdf_html)
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = (
            f'inline; filename="kwargana-daily-{report.report_date}-v{report.version}.pdf"'
        )
        return resp


class DailyReportResendView(APIView):
    permission_classes = [IsOwner]

    @extend_schema(request=None, responses={200: DailyReportSerializer}, tags=["Reports"])
    def post(self, request: Request, pk: UUID) -> Response:
        report = DailyReport.objects.filter(id=pk).first()
        if not report:
            return Response({"detail": "Daily report not found."}, status=status.HTTP_404_NOT_FOUND)
        updated = deliver_daily_report_email(report)
        return Response(DailyReportSerializer(updated).data)


class DailyReportRegenerateView(APIView):
    permission_classes = [IsOwner]

    @extend_schema(request=None, responses={200: DailyReportSerializer}, tags=["Reports"])
    def post(self, request: Request, pk: UUID) -> Response:
        report = DailyReport.objects.filter(id=pk).first()
        if not report:
            return Response({"detail": "Daily report not found."}, status=status.HTTP_404_NOT_FOUND)
        regenerated = generate_and_send_daily_report(
            report.report_date, force_regenerate=True, send_email=True
        )
        return Response(DailyReportSerializer(regenerated).data)
