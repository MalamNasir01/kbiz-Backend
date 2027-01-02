from django.urls import path

from apps.reports.views import (
    AnalysisView,
    DailyReportListView,
    DailyReportPdfView,
    DailyReportRegenerateView,
    DailyReportResendView,
    DashboardView,
    ReportExportView,
)

urlpatterns = [
    path("dashboard/", DashboardView.as_view(), name="dashboard"),
    path("analysis/", AnalysisView.as_view(), name="analysis"),
    path("reports/daily/", DailyReportListView.as_view(), name="daily-report-list"),
    path("reports/daily/<uuid:pk>/pdf/", DailyReportPdfView.as_view(), name="daily-report-pdf"),
    path("reports/daily/<uuid:pk>/resend/", DailyReportResendView.as_view(), name="daily-report-resend"),
    path(
        "reports/daily/<uuid:pk>/regenerate/",
        DailyReportRegenerateView.as_view(),
        name="daily-report-regenerate",
    ),
    path("reports/<str:report_type>/", ReportExportView.as_view(), name="report-export"),
]
