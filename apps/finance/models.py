from __future__ import annotations

import uuid

from django.conf import settings
from django.core.files.storage import Storage, storages
from django.db import models
from django.utils import timezone

from apps.business_units.models import BusinessUnit


def private_storage() -> Storage:
    return storages["private"]


class ExpenseCategory(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="expense_categories",
    )
    name = models.CharField(max_length=120)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Expense(models.Model):
    """
    Operating overhead expenses (rent, generator fuel, admin salaries, utilities).
    NEVER log stock purchases, feed internal use, or crop inputs here — those are capitalized
    in inventory/WIP and recognized once as COGS when sold.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_unit = models.ForeignKey(
        BusinessUnit, on_delete=models.PROTECT, related_name="expenses"
    )
    category = models.ForeignKey(
        ExpenseCategory, on_delete=models.PROTECT, related_name="expenses"
    )
    amount_kobo = models.BigIntegerField()
    expense_date = models.DateField(default=timezone.localdate, db_index=True)
    note = models.TextField(blank=True, default="")
    receipt_image = models.ImageField(
        upload_to="expense_receipts/%Y/%m/", storage=private_storage, null=True, blank=True
    )
    receipt_url = models.URLField(max_length=500, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_expenses",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-expense_date", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_kobo__gte=0), name="expense_amount_kobo_gte_0"
            )
        ]

    def __str__(self) -> str:
        return f"{self.category.name}: {self.amount_kobo} kobo ({self.expense_date})"
