from __future__ import annotations

from typing import cast

from django.db.models import Q
from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied

from apps.accounts.models import User, UserRole
from apps.accounts.permissions import (
    IsOwnerOrManager,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.audit.services import record_audit_event
from apps.finance.models import Expense, ExpenseCategory
from apps.finance.serializers import ExpenseCategorySerializer, ExpenseSerializer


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
            after_data={"amount_kobo": exp.amount_kobo, "category": exp.category.name},
        )

    def perform_update(self, serializer):
        user = cast(User, self.request.user)
        unit = serializer.validated_data.get("business_unit", serializer.instance.business_unit)
        assert_unit_access(user, unit.id)
        serializer.save()
