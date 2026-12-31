from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.reports.services import process_queued_emails


class Command(BaseCommand):
    help = "Process queued EmailJob rows for Cloud Run Job / Cloud Scheduler."

    def handle(self, *args, **options):
        sent = process_queued_emails()
        self.stdout.write(self.style.SUCCESS(f"Processed and sent {sent} queued email(s)."))
