from __future__ import annotations

from typing import cast

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from apps.accounts.models import User, UserRole
from apps.accounts.permissions import (
    IsOwnerOrManager,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.audit.services import record_audit_event
from apps.inventory.models import MovementType
from apps.inventory.services import record_stock_movement
from apps.purchasing.models import Purchase, PurchaseStatus, Supplier
from apps.purchasing.serializers import PurchaseSerializer, SupplierSerializer


class SupplierViewSet(viewsets.ModelViewSet):
    queryset = Supplier.objects.all()
    serializer_class = SupplierSerializer
    permission_classes = [IsOwnerOrManager]
    filterset_fields = ["business_unit", "is_active"]
    search_fields = ["name", "phone_e164", "email"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Supplier.objects.none()
        user = cast(User, self.request.user)
        if user.role == UserRole.OWNER:
            return Supplier.objects.all()
        return Supplier.objects.filter(
            Q(business_unit_id__in=accessible_unit_ids(user)) | Q(business_unit__isnull=True)
        )

    def perform_create(self, serializer):
        unit = serializer.validated_data.get("business_unit")
        user = cast(User, self.request.user)
        if unit is not None:
            assert_unit_access(user, unit.id)
        elif user.role != UserRole.OWNER:
            raise PermissionDenied("Only the Owner can create global suppliers.")
        serializer.save()


class PurchaseViewSet(viewsets.ModelViewSet):
    queryset = Purchase.objects.select_related("supplier", "business_unit").prefetch_related(
        "lines__variant__product"
    )
    serializer_class = PurchaseSerializer
    permission_classes = [IsOwnerOrManager]
    filterset_fields = ["business_unit", "supplier", "status"]
    search_fields = ["reference_number", "supplier__name"]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Purchase.objects.none()
        return self.queryset.filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )

    def perform_create(self, serializer):
        user = cast(User, self.request.user)
        assert_unit_access(user, serializer.validated_data["business_unit"].id)
        serializer.save(created_by=user)

    @extend_schema(request=None, responses={200: PurchaseSerializer}, tags=["Purchasing"])
    @action(detail=True, methods=["post"], url_path="receive")
    def receive(self, request: Request, pk=None) -> Response:
        user = cast(User, request.user)
        with transaction.atomic():
            purchase = (
                Purchase.objects.select_for_update()
                .prefetch_related("lines__variant")
                .filter(id=pk)
                .first()
            )
            if not purchase:
                return Response({"detail": "Purchase not found."}, status=status.HTTP_404_NOT_FOUND)
            assert_unit_access(user, purchase.business_unit_id)

            if purchase.status != PurchaseStatus.DRAFT:
                raise ValidationError(
                    {"detail": f"Cannot receive purchase in status '{purchase.status}'."}
                )

            for line in purchase.lines.all():
                record_stock_movement(
                    variant_id=line.variant_id,
                    movement_type=MovementType.PURCHASE,
                    qty_delta=line.qty,
                    unit_cost_kobo=line.unit_cost_kobo,
                    reason=f"Received purchase {purchase.reference_number}",
                    source_type="purchase",
                    source_id=purchase.id,
                    actor=user,
                    update_wac=True,
                )

            purchase.status = PurchaseStatus.RECEIVED
            purchase.received_at = timezone.now()
            purchase.received_by = user
            purchase.save(update_fields=["status", "received_at", "received_by"])

            record_audit_event(
                actor=user,
                action="purchase.received",
                entity_type="Purchase",
                entity_id=purchase.id,
                business_unit_id=purchase.business_unit_id,
                after_data={
                    "reference_number": purchase.reference_number,
                    "total_cost_kobo": purchase.total_cost_kobo,
                },
            )
        purchase.refresh_from_db()
        return Response(PurchaseSerializer(purchase).data)
