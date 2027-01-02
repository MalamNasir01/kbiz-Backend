from __future__ import annotations

from typing import cast

from django.db import transaction
from django.db.models import Q
from django.http import FileResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.request import Request

from apps.accounts.models import User, UserRole
from apps.accounts.permissions import (
    IsOwnerOrManager,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.audit.services import record_audit_event
from apps.finance.models import Expense, ExpenseCategory
from apps.finance.serializers import ExpenseCategorySerializer, ExpenseSerializer


def _expense_facts(expense: Expense) -> dict[str, object]:
    return {
        "amount_kobo": expense.amount_kobo,
        "category": expense.category.name,
        "expense_date": str(expense.expense_date),
        "note": expense.note,
    }


class ExpenseCategoryViewSet(viewsets.ModelViewSet):
    queryset = ExpenseCategory.objects.all()
    serializer_class = ExpenseCategorySerializer
    permission_classes = [IsOwnerOrManager]
    filterset_fields = ["business_unit", "is_active"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return ExpenseCategory.objects.none()
        user = cast(User, self.request.user)
        if user.role == UserRole.OWNER:
            return ExpenseCategory.objects.all()
        return ExpenseCategory.objects.filter(
            Q(business_unit_id__in=accessible_unit_ids(user)) | Q(business_unit__isnull=True)
        )

    def perform_create(self, serializer):
        unit = serializer.validated_data.get("business_unit")
        user = cast(User, self.request.user)
        if unit is not None:
            assert_unit_access(user, unit.id)
        elif user.role != UserRole.OWNER:
            raise PermissionDenied("Only the Owner can create global expense categories.")
        serializer.save()


class ExpenseViewSet(viewsets.ModelViewSet):
    queryset = Expense.objects.select_related("business_unit", "category", "created_by").all()
    serializer_class = ExpenseSerializer
    permission_classes = [IsOwnerOrManager]
    filterset_fields = ["business_unit", "category", "expense_date"]
    search_fields = ["note", "category__name"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Expense.objects.none()
        return self.queryset.filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )

    def perform_create(self, serializer):
        user = cast(User, self.request.user)
        unit = serializer.validated_data["business_unit"]
        assert_unit_access(user, unit.id)
        exp = serializer.save(created_by=user)
        record_audit_event(
            actor=user,
            action="expense.created",
            entity_type="Expense",
            entity_id=exp.id,
            business_unit_id=unit.id,
            after_data=_expense_facts(exp),
        )

    def perform_update(self, serializer):
        user = cast(User, self.request.user)
        unit = serializer.validated_data.get("business_unit", serializer.instance.business_unit)
        assert_unit_access(user, unit.id)
        before = _expense_facts(serializer.instance)
        exp = serializer.save()
        record_audit_event(
            actor=user,
            action="expense.updated",
            entity_type="Expense",
            entity_id=exp.id,
            business_unit_id=exp.business_unit_id,
            before_data=before,
            after_data=_expense_facts(exp),
        )

    def perform_destroy(self, instance):
        with transaction.atomic():
            record_audit_event(
                actor=self.request.user,
                action="expense.deleted",
                entity_type="Expense",
                entity_id=instance.id,
                business_unit_id=instance.business_unit_id,
                after_data=_expense_facts(instance),
            )
            instance.delete()

    @extend_schema(responses={(200, "image/*"): OpenApiTypes.BINARY}, tags=["Finance"])
    @action(detail=True, methods=["get"], url_path="receipt")
    def receipt(self, request: Request, pk=None) -> FileResponse:
        """Send the receipt picture to an owner, or a manager of that business unit."""
        expense = self.get_object()
        if not expense.receipt_image:
            raise NotFound("This expense has no receipt picture.")
        try:
            picture = expense.receipt_image.open("rb")
        except FileNotFoundError as exc:
            raise NotFound("The receipt picture is missing from storage.") from exc
        response = FileResponse(picture, filename=expense.receipt_image.name.rsplit("/", 1)[-1])
        response["Cache-Control"] = "private, no-store"
        return response
