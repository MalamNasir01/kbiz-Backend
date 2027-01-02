from __future__ import annotations

from typing import cast
from uuid import UUID

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.accounts.permissions import (
    IsOwnerOrManager,
    IsStaffUser,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.audit.services import record_audit_event
from apps.catalog.models import ProductVariant
from apps.inventory.models import (
    ConflictStatus,
    LowStockAlert,
    MovementType,
    OfflineStockConflict,
    StockBalance,
    StockMovement,
)
from apps.inventory.serializers import (
    LowStockAlertSerializer,
    ManualStockAdjustmentSerializer,
    OfflineStockConflictSerializer,
    ReconciliationResponseSerializer,
    ResolveConflictSerializer,
    RestockSerializer,
    StockBalanceAdminSerializer,
    StockBalanceNoCostSerializer,
    StockMovementAdminSerializer,
    StockMovementNoCostSerializer,
)
from apps.inventory.services import reconcile_stock, record_stock_movement


class StockBalanceListView(generics.ListAPIView):
    permission_classes = [IsStaffUser]
    filterset_fields = ["business_unit"]
    search_fields = ["variant__sku", "variant__barcode", "variant__product__name"]

    def get_serializer_class(self):
        user = getattr(self.request, "user", None)
        if user and getattr(user, "can_view_costs_and_profit", False):
            return StockBalanceAdminSerializer
        return StockBalanceNoCostSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return StockBalance.objects.none()
        return (
            StockBalance.objects.select_related("variant", "variant__product", "variant__uom")
            .filter(business_unit_id__in=accessible_unit_ids(cast(User, self.request.user)))
            .order_by("variant__product__name", "variant__sku")
        )


class StockMovementListView(generics.ListAPIView):
    permission_classes = [IsStaffUser]
    filterset_fields = ["business_unit", "variant", "movement_type", "source_type"]
    search_fields = ["variant__sku", "reason"]

    def get_serializer_class(self):
        user = getattr(self.request, "user", None)
        if user and getattr(user, "can_view_costs_and_profit", False):
            return StockMovementAdminSerializer
        return StockMovementNoCostSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return StockMovement.objects.none()
        return StockMovement.objects.select_related("variant", "variant__product", "created_by").filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )


class ManualStockAdjustmentView(APIView):
    permission_classes = [IsOwnerOrManager]

    @extend_schema(
        request=ManualStockAdjustmentSerializer,
        responses={201: StockMovementAdminSerializer},
        tags=["Inventory"],
    )
    def post(self, request: Request) -> Response:
        serializer = ManualStockAdjustmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = cast(User, request.user)
        variant = ProductVariant.objects.filter(id=serializer.validated_data["variant"]).first()
        if not variant:
            raise ValidationError({"variant": "Product variant not found."})
        assert_unit_access(user, variant.business_unit_id)

        movement = record_stock_movement(
            variant_id=variant.id,
            movement_type=serializer.validated_data["movement_type"],
            qty_delta=serializer.validated_data["qty_delta"],
            reason=serializer.validated_data["reason"],
            source_type="manual_adjustment",
            actor=user,
        )
        record_audit_event(
            actor=user,
            action=f"stock.{movement.movement_type}",
            entity_type="StockMovement",
            entity_id=movement.id,
            business_unit_id=variant.business_unit_id,
            after_data={
                "item": f"{variant.product.name} {variant.size_label}".strip(),
                "sku": variant.sku,
                "qty_delta": str(movement.qty_delta),
                "reason": movement.reason,
            },
        )
        return Response(StockMovementAdminSerializer(movement).data, status=status.HTTP_201_CREATED)


class RestockView(APIView):
    permission_classes = [IsOwnerOrManager]

    @extend_schema(
        request=RestockSerializer, responses={201: StockMovementAdminSerializer}, tags=["Inventory"]
    )
    def post(self, request: Request) -> Response:
        """New goods have arrived: add them to stock and average in what they cost."""
        serializer = RestockSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = cast(User, request.user)
        variant = ProductVariant.objects.filter(id=data["variant"]).first()
        if not variant:
            raise ValidationError({"variant": "Product size not found."})
        assert_unit_access(user, variant.business_unit_id)
        movement = record_stock_movement(
            variant_id=variant.id,
            movement_type=MovementType.PURCHASE,
            qty_delta=data["quantity"],
            unit_cost_kobo=data.get("unit_cost_kobo"),
            reason=data["note"] or "New stock",
            source_type="restock",
            actor=user,
            update_wac=True,
        )
        record_audit_event(
            actor=user,
            action="stock.restocked",
            entity_type="StockMovement",
            entity_id=movement.id,
            business_unit_id=variant.business_unit_id,
            after_data={
                "item": f"{variant.product.name} {variant.size_label}".strip(),
                "sku": variant.sku,
                "quantity": str(movement.qty_delta),
                "unit_cost_kobo": movement.unit_cost_kobo,
            },
        )
        return Response(StockMovementAdminSerializer(movement).data, status=status.HTTP_201_CREATED)


class StockReconciliationView(APIView):
    permission_classes = [IsOwnerOrManager]

    @extend_schema(
        request=None,
        responses={200: ReconciliationResponseSerializer},
        tags=["Inventory"],
    )
    def post(self, request: Request) -> Response:
        unit_param = request.query_params.get("business_unit")
        try:
            unit_uuid = UUID(unit_param) if unit_param else None
        except ValueError as exc:
            raise ValidationError({"business_unit": "Invalid business_unit UUID."}) from exc
        if unit_uuid:
            assert_unit_access(cast(User, request.user), unit_uuid)
        result = reconcile_stock(unit_uuid)
        return Response(result)


class LowStockAlertListView(generics.ListAPIView):
    permission_classes = [IsOwnerOrManager]
    serializer_class = LowStockAlertSerializer
    filterset_fields = ["business_unit", "variant"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return LowStockAlert.objects.none()
        return LowStockAlert.objects.select_related("variant", "variant__product").filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )


class LowStockAlertAckView(APIView):
    permission_classes = [IsOwnerOrManager]

    @extend_schema(request=None, responses={200: LowStockAlertSerializer}, tags=["Inventory"])
    def post(self, request: Request, pk: UUID) -> Response:
        user = cast(User, request.user)
        alert = LowStockAlert.objects.filter(id=pk).first()
        if not alert:
            return Response({"detail": "Alert not found."}, status=status.HTTP_404_NOT_FOUND)
        assert_unit_access(user, alert.business_unit_id)
        if not alert.acknowledged_at:
            alert.acknowledged_by = user
            alert.acknowledged_at = timezone.now()
            alert.save(update_fields=["acknowledged_by", "acknowledged_at"])
        return Response(LowStockAlertSerializer(alert).data)


class OfflineStockConflictListView(generics.ListAPIView):
    permission_classes = [IsOwnerOrManager]
    serializer_class = OfflineStockConflictSerializer
    filterset_fields = ["business_unit", "status"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return OfflineStockConflict.objects.none()
        return OfflineStockConflict.objects.select_related("variant", "variant__product").filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )


class OfflineStockConflictResolveView(APIView):
    permission_classes = [IsOwnerOrManager]

    @extend_schema(
        request=ResolveConflictSerializer,
        responses={200: OfflineStockConflictSerializer},
        tags=["Inventory"],
    )
    def post(self, request: Request, pk: UUID) -> Response:
        serializer = ResolveConflictSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = cast(User, request.user)
        conflict = OfflineStockConflict.objects.filter(id=pk).first()
        if not conflict:
            return Response({"detail": "Conflict not found."}, status=status.HTTP_404_NOT_FOUND)
        assert_unit_access(user, conflict.business_unit_id)
        conflict.status = ConflictStatus.RESOLVED
        conflict.resolution_note = serializer.validated_data["resolution_note"]
        conflict.resolved_by = user
        conflict.resolved_at = timezone.now()
        conflict.save(update_fields=["status", "resolution_note", "resolved_by", "resolved_at"])
        record_audit_event(
            actor=user,
            action="inventory.offline_conflict_resolved",
            entity_type="OfflineStockConflict",
            entity_id=conflict.id,
            business_unit_id=conflict.business_unit_id,
            after_data={"resolution_note": conflict.resolution_note},
        )
        return Response(OfflineStockConflictSerializer(conflict).data)
