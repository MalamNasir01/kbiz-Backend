from __future__ import annotations

from datetime import date

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.finance.engine import LAGOS_TZ
from apps.reports.services import generate_and_send_daily_report


class Command(BaseCommand):
    help = "Generate and email the daily 21:00 Africa/Lagos PDF report (idempotent on retries)."

    def add_arguments(self, parser):
        parser.add_argument("--date", default=None, help="Report date YYYY-MM-DD (default: today WAT)")
        parser.add_argument("--force", action="store_true", help="Force regenerate and resend")

    def handle(self, *args, **options):
        report_date = (
            date.fromisoformat(options["date"])
            if options["date"]
            else timezone.now().astimezone(LAGOS_TZ).date()
        )
        report = generate_and_send_daily_report(
            report_date, force_regenerate=bool(options["force"])
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"DailyReport {report.report_date} v{report.version}: status={report.status}"
            )
        )
