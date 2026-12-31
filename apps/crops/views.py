from __future__ import annotations

from typing import cast

from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from apps.accounts.models import User
from apps.accounts.permissions import (
    IsFarmAccess,
    IsOwnerOrManager,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.catalog.models import ProductVariant
from apps.crops.models import CropCycleCost, Field, PlantingCycle
from apps.crops.serializers import (
    CreateCropCycleCostRequestSerializer,
    CreateCropHarvestRequestSerializer,
    CreateCropInputRequestSerializer,
    CropCycleCostSerializer,
    CropHarvestRecordSerializer,
    CropInputUsageSerializer,
    CycleSummaryResponseSerializer,
    FieldSerializer,
    PlantingCycleSerializer,
)
from apps.crops.services import (
    compute_cycle_summary,
    record_crop_harvest,
    record_crop_input_usage,
)


class FieldViewSet(viewsets.ModelViewSet):
    queryset = Field.objects.select_related("business_unit").all()
    serializer_class = FieldSerializer
    permission_classes = [IsFarmAccess]
    filterset_fields = ["business_unit", "is_active"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Field.objects.none()
        return self.queryset.filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )

    def perform_create(self, serializer):
        unit = serializer.validated_data["business_unit"]
        assert_unit_access(cast(User, self.request.user), unit.id)
        if not unit.enable_crops:
            raise ValidationError({"business_unit": "Crops module is not enabled for this unit."})
        serializer.save()


class PlantingCycleViewSet(viewsets.ModelViewSet):
    queryset = PlantingCycle.objects.select_related("business_unit", "field").all()
    serializer_class = PlantingCycleSerializer
    permission_classes = [IsFarmAccess]
    filterset_fields = ["business_unit", "field", "status"]
    search_fields = ["cycle_code", "crop_name"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return PlantingCycle.objects.none()
        return self.queryset.filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )

    def perform_create(self, serializer):
        unit = serializer.validated_data["business_unit"]
        field = serializer.validated_data["field"]
        assert_unit_access(cast(User, self.request.user), unit.id)
        if not unit.enable_crops:
            raise ValidationError({"business_unit": "Crops module is not enabled for this unit."})
        if field.business_unit_id != unit.id:
            raise ValidationError({"field": "Field must belong to the selected business unit."})
        serializer.save()

    @extend_schema(responses={200: CycleSummaryResponseSerializer}, tags=["Crops"])
    @action(detail=True, methods=["get"], url_path="summary")
    def summary(self, request: Request, pk=None) -> Response:
        cycle = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, cycle.business_unit_id)
        return Response(
            compute_cycle_summary(cycle, include_financials=user.can_view_costs_and_profit)
        )

    @extend_schema(
        request=CreateCropInputRequestSerializer,
        responses={201: CropInputUsageSerializer},
        tags=["Crops"],
    )
    @action(detail=True, methods=["post"], url_path="inputs")
    def inputs(self, request: Request, pk=None) -> Response:
        cycle = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, cycle.business_unit_id)
        serializer = CreateCropInputRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        variant = ProductVariant.objects.filter(id=d["variant"]).first()
        if not variant:
            raise ValidationError({"variant": "Input variant not found."})
        usage = record_crop_input_usage(
            cycle=cycle,
            variant=variant,
            qty_used=d["qty_used"],
            usage_date=d["usage_date"],
            notes=d["notes"],
            actor=user,
        )
        return Response(CropInputUsageSerializer(usage).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        request=CreateCropCycleCostRequestSerializer,
        responses={201: CropCycleCostSerializer},
        tags=["Crops"],
    )
    @action(
        detail=True,
        methods=["post"],
        url_path="costs",
        permission_classes=[IsOwnerOrManager],
    )
    def costs(self, request: Request, pk=None) -> Response:
        cycle = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, cycle.business_unit_id)
        serializer = CreateCropCycleCostRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        cost = CropCycleCost.objects.create(
            cycle=cycle,
            cost_type=d["cost_type"],
            description=d["description"],
            amount_kobo=d["amount_kobo"],
            cost_date=d["cost_date"],
            recorded_by=user,
        )
        return Response(CropCycleCostSerializer(cost).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        request=CreateCropHarvestRequestSerializer,
        responses={201: CropHarvestRecordSerializer},
        tags=["Crops"],
    )
    @action(detail=True, methods=["post"], url_path="harvests")
    def harvests(self, request: Request, pk=None) -> Response:
        cycle = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, cycle.business_unit_id)
        serializer = CreateCropHarvestRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        variant = ProductVariant.objects.filter(id=d["harvest_variant"]).first()
        if not variant:
            raise ValidationError({"harvest_variant": "Harvest variant not found."})
        rec = record_crop_harvest(
            cycle=cycle,
            harvest_variant=variant,
            harvested_qty=d["harvested_qty"],
            loss_qty=d["loss_qty"],
            harvest_date=d["harvest_date"],
            notes=d["notes"],
            actor=user,
        )
        return Response(CropHarvestRecordSerializer(rec).data, status=status.HTTP_201_CREATED)
