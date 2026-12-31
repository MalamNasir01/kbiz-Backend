from __future__ import annotations

from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework import generics, viewsets
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import (
    IsOwner,
    IsOwnerOrManager,
    IsStaffUser,
    accessible_unit_ids,
    assert_unit_access,
)
from apps.audit.services import record_audit_event
from apps.business_units.models import BusinessUnit, SystemSetting, UnitOfMeasure
from apps.business_units.serializers import (
    BusinessUnitSerializer,
    PublicBusinessUnitSerializer,
    PublicStorefrontConfigSerializer,
    SystemSettingSerializer,
    UnitOfMeasureSerializer,
)


class BusinessUnitViewSet(viewsets.ModelViewSet):
    queryset = BusinessUnit.objects.all()
    serializer_class = BusinessUnitSerializer

    def get_permissions(self):
        if self.action in {"list", "retrieve"}:
            return [IsStaffUser()]
        return [IsOwner()]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return BusinessUnit.objects.none()
        user = self.request.user
        qs = BusinessUnit.objects.all()
        if user.role == "owner":
            return qs
        return qs.filter(id__in=accessible_unit_ids(user), is_active=True)

    def perform_create(self, serializer):
        unit = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="business_unit.created",
            entity_type="BusinessUnit",
            entity_id=unit.id,
            business_unit_id=unit.id,
            after_data=BusinessUnitSerializer(unit).data,
        )

    def perform_update(self, serializer):
        before = BusinessUnitSerializer(serializer.instance).data
        unit = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="business_unit.updated",
            entity_type="BusinessUnit",
            entity_id=unit.id,
            business_unit_id=unit.id,
            before_data=before,
            after_data=BusinessUnitSerializer(unit).data,
        )


class UnitOfMeasureViewSet(viewsets.ModelViewSet):
    queryset = UnitOfMeasure.objects.select_related("base_uom", "business_unit").all()
    serializer_class = UnitOfMeasureSerializer

    def get_permissions(self):
        if self.action in {"list", "retrieve"}:
            return [IsStaffUser()]
        return [IsOwnerOrManager()]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return UnitOfMeasure.objects.none()
        user = self.request.user
        qs = UnitOfMeasure.objects.select_related("base_uom", "business_unit").all()
        unit_id = self.request.query_params.get("business_unit")
        if unit_id:
            qs = qs.filter(Q(business_unit_id=unit_id) | Q(business_unit__isnull=True))
        if user.role == "owner":
            return qs
        return qs.filter(Q(business_unit_id__in=accessible_unit_ids(user)) | Q(business_unit__isnull=True))

    def perform_create(self, serializer):
        unit = serializer.validated_data.get("business_unit")
        if unit is not None:
            assert_unit_access(self.request.user, unit.id)
        elif self.request.user.role != "owner":
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("Only the Owner can create global units of measure.")
        serializer.save()


class SystemSettingView(APIView):
    permission_classes = [IsOwner]

    @extend_schema(responses={200: SystemSettingSerializer}, tags=["Settings"])
    def get(self, request: Request) -> Response:
        setting = SystemSetting.get_solo()
        return Response(SystemSettingSerializer(setting).data)

    @extend_schema(
        request=SystemSettingSerializer,
        responses={200: SystemSettingSerializer},
        tags=["Settings"],
    )
    def patch(self, request: Request) -> Response:
        setting = SystemSetting.get_solo()
        before = SystemSettingSerializer(setting).data
        serializer = SystemSettingSerializer(setting, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        record_audit_event(
            actor=request.user,
            action="settings.updated",
            entity_type="SystemSetting",
            entity_id="1",
            before_data=before,
            after_data=serializer.data,
        )
        return Response(serializer.data)


class PublicBusinessUnitListView(generics.ListAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = PublicBusinessUnitSerializer
    pagination_class = None

    def get_queryset(self):
        return BusinessUnit.objects.filter(is_active=True, sells_online=True)


class PublicStorefrontConfigView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(responses={200: PublicStorefrontConfigSerializer}, tags=["Storefront"])
    def get(self, request: Request) -> Response:
        setting = SystemSetting.get_solo()
        return Response(PublicStorefrontConfigSerializer(setting).data)
