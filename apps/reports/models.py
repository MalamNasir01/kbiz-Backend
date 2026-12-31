from __future__ import annotations

import uuid

from django.db import models


class DailyReportStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    GENERATED = "generated", "Generated"
    SENT = "sent", "Sent"
    FAILED = "failed", "Failed"
    UPDATED_NEEDS_REGEN = "updated_needs_regen", "Updated (needs regeneration)"


class EmailJobStatus(models.TextChoices):
    QUEUED = "queued", "Queued"
    SENT = "sent", "Sent"
    FAILED = "failed", "Failed"


class DailyReport(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    report_date = models.DateField(db_index=True)
    window_start = models.DateTimeField()
    window_end = models.DateTimeField()
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(
        max_length=24,
        choices=DailyReportStatus.choices,
        default=DailyReportStatus.PENDING,
        db_index=True,
    )
    summary_json = models.JSONField(default=dict)
    pdf_html = models.TextField(blank=True, default="")
    recipients_json = models.JSONField(default=list)
    sent_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-window_end"]
        constraints = [
            models.UniqueConstraint(
                fields=["window_start", "window_end"],
                name="unique_daily_report_window",
            )
        ]

    def __str__(self) -> str:
        return f"DailyReport {self.report_date} v{self.version} ({self.status})"


class EmailJob(models.Model):
    """PostgreSQL-backed email queue for Cloud Run Job processing without Redis/Celery."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    idempotency_key = models.CharField(max_length=160, unique=True)
    to_emails = models.JSONField(default=list)
    subject = models.CharField(max_length=255)
    body_text = models.TextField()
    attachment_filename = models.CharField(max_length=160, blank=True, default="")
    attachment_content_type = models.CharField(max_length=80, blank=True, default="")
    attachment_b64 = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=16, choices=EmailJobStatus.choices, default=EmailJobStatus.QUEUED, db_index=True
    )
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"EmailJob {self.subject} ({self.status})"
