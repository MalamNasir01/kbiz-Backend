from __future__ import annotations

from typing import cast

from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from apps.accounts.models import User
from apps.accounts.permissions import IsFarmAccess, accessible_unit_ids, assert_unit_access
from apps.catalog.models import ProductVariant
from apps.poultry.models import FlockBatch
from apps.poultry.serializers import (
    CreateFlockBirdEventSerializer,
    CreateFlockDailyRecordSerializer,
    FlockBatchAdminSerializer,
    FlockBatchNoCostSerializer,
    FlockBirdEventSerializer,
    FlockDailyRecordSerializer,
    FlockSummaryResponseSerializer,
)
from apps.poultry.services import (
    compute_flock_summary,
    record_flock_bird_event,
    record_flock_daily_log,
)


class FlockBatchViewSet(viewsets.ModelViewSet):
    queryset = FlockBatch.objects.select_related("business_unit", "bird_variant", "egg_variant").all()
    permission_classes = [IsFarmAccess]
    filterset_fields = ["business_unit", "status", "bird_type"]
    search_fields = ["batch_code", "bird_type", "house", "source"]

    def get_serializer_class(self):
        user = getattr(self.request, "user", None)
        if user and getattr(user, "can_view_costs_and_profit", False):
            return FlockBatchAdminSerializer
        return FlockBatchNoCostSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return FlockBatch.objects.none()
        return self.queryset.filter(
            business_unit_id__in=accessible_unit_ids(cast(User, self.request.user))
        )

    def perform_create(self, serializer):
        unit = serializer.validated_data["business_unit"]
        assert_unit_access(cast(User, self.request.user), unit.id)
        if not unit.enable_poultry:
            raise ValidationError({"business_unit": "Poultry module is not enabled for this unit."})
        serializer.save()

    @extend_schema(responses={200: FlockSummaryResponseSerializer}, tags=["Poultry"])
    @action(detail=True, methods=["get"], url_path="summary")
    def summary(self, request: Request, pk=None) -> Response:
        batch = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, batch.business_unit_id)
        data = compute_flock_summary(batch, include_financials=user.can_view_costs_and_profit)
        return Response(data)

    @extend_schema(
        request=CreateFlockDailyRecordSerializer,
        responses={200: FlockDailyRecordSerializer(many=True), 201: FlockDailyRecordSerializer},
        tags=["Poultry"],
    )
    @action(detail=True, methods=["get", "post"], url_path="daily-records")
    def daily_records(self, request: Request, pk=None) -> Response:
        batch = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, batch.business_unit_id)

        if request.method == "GET":
            return Response(FlockDailyRecordSerializer(batch.daily_records.all(), many=True).data)

        serializer = CreateFlockDailyRecordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        feed_v = (
            ProductVariant.objects.filter(id=d["feed_variant"]).first() if d["feed_variant"] else None
        )
        egg_v = (
            ProductVariant.objects.filter(id=d["egg_variant"]).first() if d["egg_variant"] else None
        )
        rec = record_flock_daily_log(
            batch=batch,
            record_date=d["record_date"],
            deaths_count=d["deaths_count"],
            death_cause=d["death_cause"],
            feed_variant=feed_v,
            feed_qty_used=d["feed_qty_used"],
            egg_variant=egg_v,
            good_eggs_qty=d["good_eggs_qty"],
            broken_eggs_qty=d["broken_eggs_qty"],
            medication_note=d["medication_note"],
            medication_cost_kobo=d["medication_cost_kobo"],
            actor=user,
        )
        return Response(FlockDailyRecordSerializer(rec).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        request=CreateFlockBirdEventSerializer,
        responses={201: FlockBirdEventSerializer},
        tags=["Poultry"],
    )
    @action(detail=True, methods=["post"], url_path="bird-events")
    def bird_events(self, request: Request, pk=None) -> Response:
        batch = self.get_object()
        user = cast(User, request.user)
        assert_unit_access(user, batch.business_unit_id)
        serializer = CreateFlockBirdEventSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        ev = record_flock_bird_event(
            batch=batch,
            event_type=d["event_type"],
            count=d["count"],
            revenue_kobo=d["revenue_kobo"],
            reason=d["reason"],
            event_date=d["event_date"],
            actor=user,
        )
        return Response(FlockBirdEventSerializer(ev).data, status=status.HTTP_201_CREATED)
